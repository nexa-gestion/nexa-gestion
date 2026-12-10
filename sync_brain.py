#!/usr/bin/env python3
# =====================================================================
#  NEXA · Sync ISPBrain (cartera Pintos / Zona Sur) -> Supabase
#  Trae DEUDA (saldo total) + estado del servicio de los clientes que
#  todavia operan en ISPBrain (Pintos) y los refleja en Nexa.
#
#  Modelo: igual que sync_ispcube.py (corre en GitHub Action 1-2x/dia).
#  Cruce: clientes de Nexa con cartera='ZONA SUR', por codigo_ispbrain = Customers.id de Brain.
#  Actualiza SOLO: deuda_antigua (deuda vieja de Brain, informativa) y
#                  estado del servicio (activo/bloqueado/baja segun Brain).
#  NO toca el campo 'deuda' de Nexa (Nexa factura aparte; arranca en 0).
#
#  AUTH: ISPBrain NO acepta el api_key suelto para /Customers/find.json.
#        Esa ruta exige SESION (login web). Por eso el script se loguea
#        con BRAIN_USER/BRAIN_PASS y usa la cookie de sesion.
#        (Confirmado 10-12-2026 inspeccionando la instancia real.)
#
#  Variables de entorno:
#    BRAIN_BASE   (default https://wispcomunicaciones.ispbrain.io)
#    BRAIN_USER   usuario de Brain
#    BRAIN_PASS   clave de Brain   <-- guardar como SECRET del repo
#    SUPABASE_URL / SUPABASE_KEY
#    DRY=1        no escribe en Supabase, solo imprime
# =====================================================================
import os, json, re, urllib.request, urllib.parse, urllib.error, http.cookiejar

BRAIN_BASE = os.environ.get("BRAIN_BASE", "https://wispcomunicaciones.ispbrain.io").rstrip("/")
BRAIN_USER = os.environ.get("BRAIN_USER", "")
BRAIN_PASS = os.environ.get("BRAIN_PASS", "")
# Supabase de Nexa (la anon key es publica; ya viaja en el index.html). Se puede pisar por env.
SB_URL = os.environ.get("SUPABASE_URL", "https://xlfntplfhdjoqrofhcwe.supabase.co").rstrip("/")
SB_KEY = os.environ.get("SUPABASE_KEY", "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6InhsZm50cGxmaGRqb3Fyb2ZoY3dlIiwicm9sZSI6ImFub24iLCJpYXQiOjE3ODA5NTIyMjEsImV4cCI6MjA5NjUyODIyMX0.7uqzHQyrir23uCQ_GUabvX5kavr3VC_6UzaOizdZJI4")
DRY = os.environ.get("DRY", "0") == "1"
UA = "Mozilla/5.0 (compatible; NexaSync/1.0)"

# --- Supabase REST --------------------------------------------------------------
def sb_get(path):
    r = urllib.request.Request(SB_URL + "/rest/v1/" + path,
        headers={"apikey": SB_KEY, "Authorization": "Bearer " + SB_KEY})
    return json.load(urllib.request.urlopen(r, timeout=60))

def sb_patch(path, body):
    r = urllib.request.Request(SB_URL + "/rest/v1/" + path, data=json.dumps(body).encode(),
        headers={"apikey": SB_KEY, "Authorization": "Bearer " + SB_KEY,
                 "Content-Type": "application/json", "Prefer": "return=minimal"}, method="PATCH")
    urllib.request.urlopen(r, timeout=60)

def _f(v):
    try: return float(str(v).replace(",", "."))
    except: return None

# --- Login web de ISPBrain (CakePHP) -> cookie de sesion ------------------------
DEBUG = os.environ.get("DEBUG", "0") == "1"

def brain_login():
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    opener.addheaders = [("User-Agent", UA)]
    # 1) GET del login: setea cookies (csrfToken) y puede traer hidden inputs
    html = opener.open(BRAIN_BASE + "/users/login", timeout=60).read().decode("utf-8", "ignore")
    # hidden inputs del form (incluye _csrfToken / _Token[...] si CakePHP los pone)
    fields = {}
    for m in re.finditer(r'<input[^>]*type="hidden"[^>]*>', html):
        tag = m.group(0)
        nm = re.search(r'name="([^"]*)"', tag)
        vl = re.search(r'value="([^"]*)"', tag)
        if nm:
            fields[nm.group(1)] = vl.group(1) if vl else ""
    # tambien detectar los names NO-hidden del form (por si el campo no se llama username/password)
    all_names = re.findall(r'<input[^>]*name="([^"]*)"', html) + re.findall(r'<select[^>]*name="([^"]*)"', html)
    if DEBUG:
        print("[debug] cookies tras GET login:", [c.name for c in cj])
        print("[debug] hidden fields:", list(fields.keys()))
        print("[debug] todos los <input/select> name=:", all_names)
        print("[debug] action del form:", (re.search(r'<form[^>]*action="([^"]*)"', html) or ["", "?"])[1] if re.search(r'<form[^>]*action="([^"]*)"', html) else "?")
    fields["username"] = BRAIN_USER
    fields["password"] = BRAIN_PASS
    # token CSRF por cookie (double-submit) -> va tambien como header
    csrf = ""
    for c in cj:
        if c.name == "csrfToken":
            csrf = c.value or ""
    data = urllib.parse.urlencode(fields).encode()
    req = urllib.request.Request(BRAIN_BASE + "/users/login", data=data,
        headers={"User-Agent": UA, "Content-Type": "application/x-www-form-urlencoded",
                 "X-CSRF-Token": csrf, "Referer": BRAIN_BASE + "/users/login"})
    resp = opener.open(req, timeout=60)
    body = resp.read().decode("utf-8", "ignore")
    if DEBUG:
        print("[debug] POST login -> status:", resp.status, "| url final:", resp.geturl())
        print("[debug] cookies tras POST:", [c.name for c in cj])
        # buscar mensajes de error visibles (sin volcar todo el html)
        hints = re.findall(r'(?i)(incorrect[^<]{0,60}|inv[aá]lid[^<]{0,60}|error[^<]{0,60}|csrf[^<]{0,60}|no autoriz[^<]{0,60}|credencial[^<]{0,60})', body)
        print("[debug] pistas de error en la respuesta:", hints[:6])
        # frase completa alrededor de 'inválid' (mensaje flash de CakePHP)
        mi = re.search(r'(?i).{0,120}inv[aá]lid.{0,120}', body)
        if mi:
            ctx = re.sub(r'<[^>]+>', ' ', mi.group(0))
            ctx = re.sub(r'\s+', ' ', ctx).strip()
            print("[debug] contexto 'inválido':", ctx)
        mt = re.search(r'<title[^>]*>([^<]*)</title>', body)
        if mt: print("[debug] title de la respuesta:", mt.group(1).strip())
    # si seguimos viendo el form de login, fallo
    if resp.geturl().endswith("/users/login") and 'name="password"' in body:
        raise SystemExit("ERROR: login de Brain fallido (revisar BRAIN_USER/BRAIN_PASS o CSRF).")
    return opener

# --- Payload DataTables de /Customers/find.json ---------------------------------
# (data, db, type, searchable, orderable) -- capturado del request real del panel
_COLS = [
    ("id", "false", "false", False, False),
    ("id", "Customers.id", "exact", True, True),
    ("created", "Customers.created", "datetime", True, True),
    ("related_labels", "Customers.related_labels", "label_options", True, True),
    ("labels_v2", "Customers.id", "labels_v2", True, False),
    ("labels_v2_sales", "Customers.id", "labels_v2_sales", True, False),
    ("invoices_no_paid", "Customers.invoices_no_paid", "integer", True, True),
    ("currency", "Customers.currency", "multi_options", True, True),
    ("total", "Customers.total", "decimal", True, True),
    ("name", "Customers.name", "string", True, True),
    ("address", "Customers.address", "string", True, True),
    ("doc_type", "Customers.doc_type", "multi_options", True, True),
    ("ident", "Customers.ident", "string", True, True),
    ("phone", "Customers.phone", "string", True, True),
    ("phone_whatsapp", "Customers.phone_whatsapp", "string", True, True),
    ("responsible", "Customers.responsible", "multi_options", True, True),
    ("cucuru_cvu", "Customers.cucuru_cvu", "string", True, True),
    ("cucuru_alias", "Customers.cucuru_alias", "string", True, True),
    ("connections_count", "Customers.connections_count", "exact", True, True),
    ("connections_blocked_count", "Customers.connections_blocked_count", "exact", True, True),
    ("connections_archived_count", "Customers.connections_archived_count", "exact", True, True),
    ("services_count", "Customers.services_count", "exact", True, True),
    ("products_count", "Customers.products_count", "exact", True, True),
    ("extras_count", "Customers.extras_count", "exact", True, True),
]

def _find_payload(length=1000):
    f = {}
    for i, (data, db, typ, se, oe) in enumerate(_COLS):
        f["columns[%d][data]" % i] = data
        f["columns[%d][name]" % i] = "" if i == 0 else data
        f["columns[%d][searchable]" % i] = "true" if se else "false"
        f["columns[%d][orderable]" % i] = "true" if oe else "false"
        f["columns[%d][search][value]" % i] = ""
        f["columns[%d][search][regex]" % i] = "false"
        f["columns_meta[%d][db]" % i] = db
        f["columns_meta[%d][type]" % i] = typ
        f["columns_meta[%d][integer]" % i] = "false"
    f["draw"] = "1"
    f["order[0][column]"] = "1"
    f["order[0][dir]"] = "desc"
    f["start"] = "0"
    f["length"] = str(length)
    f["search[value]"] = ""
    f["search[regex]"] = "false"
    f["get_total"] = "0"
    # filtros que el server EXIGE (sin esto: HTTP 500). Capturado del request real.
    f["where[0][Customers.deleted]"] = "0"
    f["where[0][Customers.status]"] = "CLIENTE"
    f["where[1][Customers.archived]"] = "0"
    return urllib.parse.urlencode(f).encode()

def brain_customers(opener):
    req = urllib.request.Request(BRAIN_BASE + "/Customers/find.json", data=_find_payload(),
        headers={"User-Agent": UA, "X-Requested-With": "XMLHttpRequest",
                 "Content-Type": "application/x-www-form-urlencoded",
                 "Referer": BRAIN_BASE + "/Customers"})
    try:
        r = opener.open(req, timeout=120)
        j = json.load(r)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "ignore")
        if DEBUG:
            print("[debug] find.json HTTP", e.code, "body:", body[:700])
        raise
    resp = j.get("response", j)
    return resp.get("data") or []

# --- Sync -----------------------------------------------------------------------
def main():
    if not (BRAIN_USER and BRAIN_PASS):
        raise SystemExit("ERROR: faltan BRAIN_USER/BRAIN_PASS.")
    opener = brain_login()
    rows = brain_customers(opener)
    print("Brain: %d clientes" % len(rows))
    if not rows:
        raise SystemExit("ERROR: Brain no devolvio clientes (revisar payload/sesion).")

    nexa = {}
    for c in sb_get("clientes?cartera=eq.ZONA%20SUR&codigo_ispbrain=not.is.null&select=id,codigo_ispbrain,estado,deuda_antigua&limit=2000") or []:
        nexa[str(c["codigo_ispbrain"])] = c
    print("Nexa cartera Zona Sur: %d" % len(nexa))

    ups = 0
    for r in rows:
        cur = nexa.get(str(r.get("id")))
        if not cur:
            continue
        upd = {}
        deuda = _f(r.get("total"))
        if deuda is not None and float(deuda) != float(cur.get("deuda_antigua") or 0):
            upd["deuda_antigua"] = deuda
        blk = int(r.get("connections_blocked_count") or 0)
        act = int(r.get("connections_count") or 0)
        est = "bloqueado" if blk > 0 else ("activo" if act > 0 else "baja")
        if est and est != cur.get("estado"):
            upd["estado"] = est
        if upd:
            if DRY:
                print("  [DRY] %s: %s" % (r.get("id"), upd))
                ups += 1
            else:
                try:
                    sb_patch("clientes?id=eq." + str(cur["id"]), upd); ups += 1
                except Exception as e:
                    print("  ERROR %s: %s" % (r.get("id"), e))
    print("%s: %d" % ("[DRY] a actualizar" if DRY else "Actualizados", ups))

if __name__ == "__main__":
    main()
