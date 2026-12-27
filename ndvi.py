"""Monitoreo del pasto por potrero con Sentinel-2.

  python ndvi.py actualizar   busca pasadas nuevas y guarda las estadisticas
  python ndvi.py mensaje      muestra el resumen sin mandarlo
  python ndvi.py avisar       manda el resumen, una sola vez por semana
  python ndvi.py avisar --ya  lo manda aunque ya haya salido esta semana

Los poligonos y nombres viajan cifrados. datos/ndvi.json solo tiene codigos (p01, p02...).
"""
import base64, hashlib, hmac, json, math, os, smtplib, ssl, statistics, struct, sys, time, zlib
import urllib.error, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path

RAIZ = Path(__file__).resolve().parent
DATOS = RAIZ / "datos"
STAC = "https://earth-search.aws.element84.com/v1/search"
PRINCIPAL, RESPALDO = "sentinel-2-c1-l2a", "sentinel-2-l2a"
SERVIDORES = ("https://e84-earth-search-sentinel-data.s3.us-west-2.amazonaws.com/",
              "https://sentinel-cogs.s3.us-west-2.amazonaws.com/")
DESDE = "2019-01-01"
VERSION = 1

# Mismas reglas que index.html. Si cambia una, cambiar la otra (pruebas/ lo controla).
BORDE_M = 10          # margen que se descarta contra el alambrado
MIN_VALIDOS = 0.60    # con menos pixeles limpios no hay dato confiable
MIN_PIXELES = 20      # potreros con menos pixeles utiles no se informan
SCL_OK, SCL_NUBE, SCL_AGUA = (4, 5), (3, 8, 9, 10), (6,)


# ---------- cifrado ----------
def clave():
    k = os.environ.get("CLAVE_CAMPO", "").strip()
    try:
        b = base64.urlsafe_b64decode(k + "=" * (-len(k) % 4))
    except ValueError:
        b = b""
    if len(b) != 32:
        sys.exit("Falta el secreto CLAVE_CAMPO o esta mal copiado.")
    return b


def cifrar(obj, k, nombre):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    iv = os.urandom(12)
    c = AESGCM(k).encrypt(iv, json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode(), nombre.encode())
    return json.dumps({"v": 1, "iv": base64.b64encode(iv).decode(), "datos": base64.b64encode(c).decode()})


def descifrar(texto, k, nombre):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    d = json.loads(texto)
    return json.loads(AESGCM(k).decrypt(base64.b64decode(d["iv"]), base64.b64decode(d["datos"]), nombre.encode()))


# ---------- calculo ----------
def escala(asset, propiedades):
    """Factor y offset segun los metadatos. Si dicen que el offset ya esta aplicado, no se repite."""
    b = (asset.get("raster:bands") or [{}])[0]
    if "scale" not in b:
        raise ValueError("la escena no informa el factor de escala")
    return b["scale"], 0 if propiedades.get("earthsearch:boa_offset_applied") is True else b.get("offset", 0)


def indice(rojo, nir, er, en):
    import numpy as np
    r = rojo.astype("float64") * er[0] + er[1]
    n = nir.astype("float64") * en[0] + en[1]
    s = n + r
    ok = (rojo > 0) & (nir > 0) & (s > 0.01)
    v = np.full(r.shape, np.nan)
    v[ok] = np.clip((n[ok] - r[ok]) / s[ok], -1, 1)
    return v


def offset_de_mas(rojo, scl, er):
    """Hay escenas cuyo metadato miente: el offset ya esta puesto. Se nota porque daria reflectancia negativa."""
    import numpy as np
    ok = np.isin(scl, SCL_OK) & (rojo > 0)
    n = int(ok.sum())
    return bool(er[1] < 0 and n > 200 and int((rojo[ok] * er[0] + er[1] < -0.02).sum()) > 0.02 * n)


def mascara(anillos, x0, y0, ancho, alto, borde=BORDE_M):
    """Pixeles de 10 m cuyo centro cae dentro del potrero y a mas de `borde` metros del limite."""
    import numpy as np
    px, py = np.meshgrid(x0 + 5 + 10 * np.arange(ancho), y0 - 5 - 10 * np.arange(alto))
    dentro, dist = np.zeros(px.shape, bool), np.full(px.shape, np.inf)
    for an in anillos:
        for (x1, y1), (x2, y2) in zip(an, an[1:]):
            if y1 != y2:
                dentro ^= ((y1 > py) != (y2 > py)) & (px < (x2 - x1) * (py - y1) / (y2 - y1) + x1)
            l2 = (x2 - x1) ** 2 + (y2 - y1) ** 2
            t = np.clip(((px - x1) * (x2 - x1) + (py - y1) * (y2 - y1)) / l2, 0, 1) if l2 else 0
            dist = np.minimum(dist, np.hypot(px - x1 - t * (x2 - x1), py - y1 - t * (y2 - y1)))
    return dentro & (dist >= borde)


def resumir(v, scl, m):
    """[ndvi o None, pixeles validos, con nube, con agua] dentro de la mascara."""
    import numpy as np
    total = int(m.sum())
    ok = m & np.isin(scl, SCL_OK) & ~np.isnan(v)
    n = int(ok.sum())
    media = round(float(v[ok].mean()), 4) if total and n / total >= MIN_VALIDOS else None
    return [media, n, int((m & np.isin(scl, SCL_NUBE)).sum()), int((m & np.isin(scl, SCL_AGUA)).sum())]


# ---------- imagenes ----------
def pedir(url, cuerpo=None, intentos=4):
    for i in range(intentos):
        try:
            r = urllib.request.Request(url, data=json.dumps(cuerpo).encode() if cuerpo else None,
                                       headers={"Content-Type": "application/json", "User-Agent": "ndvi-potreros"})
            with urllib.request.urlopen(r, timeout=60) as f:
                return json.load(f)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            if i == intentos - 1:
                raise
            time.sleep(3 * 2 ** i)


def buscar(coleccion, caja, desde, hasta):
    cuerpo = {"collections": [coleccion], "bbox": caja, "limit": 200,
              "datetime": f"{desde}T00:00:00Z/{hasta}T23:59:59Z",
              "fields": {"include": ["id", "bbox", "properties", "assets.red", "assets.nir", "assets.scl", "assets.visual"]}}
    salida = []
    while cuerpo:
        d = pedir(STAC, cuerpo)
        salida += d["features"]
        sig = next((l for l in d.get("links", []) if l["rel"] == "next"), None)
        cuerpo = sig.get("body") if sig and d["features"] else None
    return salida


def elegir(principal, respaldo):
    """Una lista de escenas por fecha. La coleccion vieja solo tapa las fechas que faltan."""
    fechas = {}
    for lista in (principal, respaldo):
        nuevas = {}
        for e in lista:
            f = e["properties"]["datetime"][:10]
            if f not in fechas:
                nuevas.setdefault(f, []).append(e)
        for f, es in nuevas.items():
            # si hay varias versiones de la misma, primero la de proceso mas nuevo
            fechas[f] = sorted(es, key=lambda e: (e["properties"].get("s2:processing_baseline", ""), e["id"]), reverse=True)[:2]
    return fechas


class Lector:
    def __init__(self, campo):
        self.p, self.cache = campo["potreros"], {}

    def grilla(self, epsg):
        if epsg not in self.cache:
            from rasterio.warp import transform
            an = {p["id"]: [list(zip(*transform(4326, epsg, [c[0] for c in a], [c[1] for c in a]))) for a in p["anillos"]]
                  for p in self.p}
            xs = [x for a in an.values() for r in a for x, _ in r]
            ys = [y for a in an.values() for r in a for _, y in r]
            x0, y0 = math.floor(min(xs) / 20) * 20 - 60, math.ceil(max(ys) / 20) * 20 + 60
            w, h = (math.ceil(max(xs) / 20) * 20 + 60 - x0) // 10, (y0 - math.floor(min(ys) / 20) * 20 + 60) // 10
            self.cache[epsg] = (x0, y0, w, h, {i: mascara(a, x0, y0, w, h) for i, a in an.items()})
        return self.cache[epsg]

    def banda(self, asset, g, bandas=1):
        import rasterio
        from rasterio.windows import Window
        if not asset["href"].startswith(SERVIDORES):
            raise ValueError("la imagen apunta a un servidor desconocido")
        x0, y0, w, h = g[:4]
        for i in range(3):
            try:
                with rasterio.open(asset["href"]) as s:
                    paso = round(s.res[0])
                    v = Window(round((x0 - s.bounds.left) / paso), round((s.bounds.top - y0) / paso), w * 10 // paso, h * 10 // paso)
                    a = s.read(bandas, window=v, boundless=True, fill_value=0)
                return a.repeat(paso // 10, -2).repeat(paso // 10, -1) if paso > 10 else a
            except rasterio.errors.RasterioIOError:
                if i == 2:
                    raise
                time.sleep(2 + 3 * i)

    def escena(self, e):
        p, a = e["properties"], e["assets"]
        epsg = p.get("proj:epsg") or int(str(p["proj:code"]).split(":")[1])
        g = self.grilla(epsg)
        r, n, scl = (self.banda(a[b], g) for b in ("red", "nir", "scl"))
        er, en = escala(a["red"], p), escala(a["nir"], p)
        if offset_de_mas(r, scl, er):
            er, en = (er[0], 0), (en[0], 0)
        return g, indice(r, n, er, en), scl

    def fecha(self, escenas):
        mejor = None
        for e in escenas:
            g, v, scl = self.escena(e)
            res = {i: resumir(v, scl, m) for i, m in g[4].items()}
            puntaje = sum(x[1] for x in res.values())
            if not mejor or puntaje > mejor[0]:
                mejor = (puntaje, res, e["id"])
            if puntaje >= 0.98 * sum(int(m.sum()) for m in g[4].values()):
                break
        return mejor[1], mejor[2]


def firma(campo, k):
    return hmac.new(k, json.dumps([[p["id"], p["anillos"]] for p in campo["potreros"]]).encode(), hashlib.sha256).hexdigest()[:16]


def actualizar(hoy=None):
    hoy = hoy or date.today()
    k = clave()
    campo = descifrar((DATOS / "campo.enc").read_text(), k, "campo")
    arch = DATOS / "ndvi.json"
    d = json.loads(arch.read_text()) if arch.exists() else {}
    f = firma(campo, k)
    if d.get("firma") != f or d.get("version") != VERSION:
        d = {"version": VERSION, "firma": f, "escenas": {}, "px": {}, "series": {p["id"]: [] for p in campo["potreros"]}}
        desde = DESDE
    else:
        desde = (date.fromisoformat(max(d["escenas"], default=DESDE)) - timedelta(days=25)).isoformat()
    lons = [c[0] for p in campo["potreros"] for a in p["anillos"] for c in a]
    lats = [c[1] for p in campo["potreros"] for a in p["anillos"] for c in a]
    caja = [min(lons), min(lats), max(lons), max(lats)]
    todas = elegir(buscar(PRINCIPAL, caja, desde, hoy), buscar(RESPALDO, caja, desde, hoy))
    nuevas = {f: e for f, e in todas.items() if f not in d["escenas"]}
    lector, fallas = Lector(campo), 0
    if nuevas:
        import rasterio
        p0 = next(iter(nuevas.values()))[0]["properties"]
        g = lector.grilla(p0.get("proj:epsg") or int(p0["proj:code"].split(":")[1]))
        d["px"] = {i: int(m.sum()) for i, m in g[4].items()}

        def tarea(par):
            try:
                with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", GDAL_HTTP_TIMEOUT=40, GDAL_HTTP_MAX_RETRY=3):
                    return par[0], lector.fecha(par[1])
            except Exception as ex:  # una fecha mala no frena al resto: se reintenta en la proxima corrida
                print(f"  {par[0]}: no se pudo leer ({type(ex).__name__}), se reintenta otro dia")
                return par[0], None
        with ThreadPoolExecutor(8) as ex:
            for f, r in ex.map(tarea, sorted(nuevas.items())):
                if r is None:
                    fallas += 1
                    continue
                d["escenas"][f] = r[1]
                for i, x in r[0].items():
                    d["series"][i].append([f, *x])
        for s in d["series"].values():
            s.sort(key=lambda x: x[0])
        d["escenas"] = dict(sorted(d["escenas"].items()))
        foto(campo, d, todas, lector, k)
    ahora = datetime.now(timezone.utc)
    # sin pasadas nuevas se anota la revision cada dos dias, para no llenar el repositorio de cambios
    if nuevas or not d.get("revisado") or ahora - datetime.fromisoformat(d["revisado"]) > timedelta(days=2):
        d["revisado"] = ahora.isoformat(timespec="minutes")
    arch.write_text(json.dumps(d, separators=(",", ":")))
    print(f"Pasadas nuevas: {len(nuevas) - fallas}. Con error: {fallas}. Total: {len(d['escenas'])}.")
    if nuevas and fallas == len(nuevas):
        sys.exit("No se pudo leer ninguna imagen.")


def png(rgb):
    alto, ancho = rgb.shape[:2]
    def parte(t, x):
        return struct.pack(">I", len(x)) + t + x + struct.pack(">I", zlib.crc32(t + x))
    filas = b"".join(b"\0" + f.astype("uint8").tobytes() for f in rgb)
    return (b"\x89PNG\r\n\x1a\n" + parte(b"IHDR", struct.pack(">IIBBBBB", ancho, alto, 8, 2, 0, 0, 0))
            + parte(b"IDAT", zlib.compress(filas, 9)) + parte(b"IEND", b""))


def foto(campo, d, todas, lector, k):
    """Guarda, cifrada, la ultima imagen limpia para pintar el mapa."""
    import numpy as np
    total = sum(d["px"].values())
    for f in sorted(todas, reverse=True):
        if f not in d["escenas"]:
            continue
        ok = sum(next((x[2] for x in reversed(s) if x[0] == f), 0) for s in d["series"].values())
        if ok < 0.9 * total:
            continue
        e = next((x for x in todas[f] if x["id"] == d["escenas"][f]), None)
        if not e:
            continue
        if d.get("foto") == f and (DATOS / "mapa.enc").exists():
            return
        g, v, scl = lector.escena(e)
        rgb = lector.banda(e["assets"]["visual"], g, [1, 2, 3]).transpose(1, 2, 0)
        q = np.where(np.isnan(v) | ~np.isin(scl, SCL_OK), 255, np.clip(np.nan_to_num(v), 0, 1) * 200).round().astype("uint8")
        epsg = e["properties"].get("proj:epsg") or int(e["properties"]["proj:code"].split(":")[1])
        (DATOS / "mapa.enc").write_text(cifrar({"fecha": f, "epsg": epsg, "x0": g[0], "y0": g[1], "w": g[2], "h": g[3],
            "rgb": base64.b64encode(png(rgb)).decode(), "ndvi": base64.b64encode(q.tobytes()).decode()}, k, "mapa"))
        d["foto"] = f
        return


# ---------- analisis (mismas reglas que index.html) ----------
def dias(a, b):
    return (date.fromisoformat(b) - date.fromisoformat(a)).days


def fechas_dudosas(series):
    """Fechas en que casi todos los potreros saltan juntos y vuelven: es nube fina o falla de imagen, no pasto."""
    malas = set()
    if len(series) < 5:
        return malas
    while len(malas) < 80:
        difs = {}
        for s in series:
            g = [r for r in s if r[1] is not None and r[0] not in malas]
            for a, b, c in zip(g, g[1:], g[2:]):
                t = dias(a[0], c[0])
                if t <= 30:
                    difs.setdefault(b[0], []).append(b[1] - a[1] - (c[1] - a[1]) * dias(a[0], b[0]) / t)
        peor = max(((abs(statistics.median(v)), f) for f, v in difs.items() if len(v) >= 0.4 * len(series)), default=(0, ""))
        if peor[0] <= 0.08:
            break
        malas.add(peor[1])
    return malas


def a_confirmar(series, malas):
    """La ultima pasada, si casi todo cae de golpe: puede ser nube fina. Se espera a la siguiente."""
    if len(series) < 5:
        return None
    ult, cambios = max((r[0] for s in series for r in s if r[1] is not None and r[0] not in malas), default=None), []
    for s in series:
        g = [r for r in s if r[1] is not None and r[0] not in malas]
        if len(g) > 1 and g[-1][0] == ult and dias(g[-2][0], ult) <= 20:
            cambios.append(g[-1][1] - g[-2][1])
    ok = len(cambios) >= len(series) / 2 and statistics.median(cambios) < -0.08 and sum(c < 0 for c in cambios) >= 0.7 * len(cambios)
    return ult if ok else None


def analizar(serie, hoy, malas=()):
    """Juzga un potrero contra su propia historia. Valores en NDVI; textos aparte."""
    g = [r for r in serie if r[1] is not None and r[0] not in malas]
    if not g or dias(g[-1][0], hoy) > 20:
        return {"estado": "sin_dato", "fecha": g[-1][0] if g else None, "valor": g[-1][1] if g else None, "anios": {}}
    f, v = g[-1][0], g[-1][1]
    pasos, i = 0, len(g) - 1
    while i > 0 and g[i - 1][1] - g[i][1] >= 0.01 and dias(g[i - 1][0], g[i][0]) <= 25:
        i, pasos = i - 1, pasos + 1
    baja, desde = g[i][1] - v, g[i][0]
    mes = max((r for r in g if dias(r[0], f) <= 30), key=lambda r: r[1])
    anio = [r[1] for r in g if dias(r[0], f) <= 365]
    anios = {}
    for a in range(int(g[0][0][:4]), int(f[:4])):
        igual = f"{a}-{f[5:]}" if f[5:] != "02-29" else f"{a}-02-28"
        x = [r[1] for r in g if abs(dias(igual, r[0])) <= 12]
        if x:
            anios[str(a)] = round(sum(x) / len(x), 4)
    e = "normal"
    if pasos >= 3 and baja >= 0.06:
        e = "cayendo"
    elif mes[1] - v >= 0.20:
        e = "bajon"
    elif len(anio) >= 15 and v >= max(anio) - 0.02 and max(anio) - min(anio) >= 0.15:
        e = "mejor"
    elif len(anios) >= 4 and v < min(anios.values()) - 0.02:
        e = "abajo"
    elif len(anios) >= 4 and v > max(anios.values()) + 0.02:
        e = "arriba"
    return {"estado": e, "fecha": f, "valor": v, "pasos": pasos, "dias": dias(desde, f), "desde": g[i][1],
            "antes": mes[1], "anios": anios}


def cien(v):
    return int(v * 100 + 0.5)


def dm(f):
    return f"{f[8:10]}/{f[5:7]}"


def palabra(v):
    n = cien(v)
    return ("casi sin verde" if n < 20 else "poco verde" if n < 35 else "verde a medias" if n < 55
            else "verde" if n < 75 else "muy verde")


def informe(campo, d, hoy):
    """Gemelo de informe() en index.html: mismo texto en la pagina y en el mail."""
    pasto = [p for p in campo["potreros"] if p["tipo"] == "pasto" and d["px"].get(p["id"], 0) >= MIN_PIXELES]
    series = [d["series"].get(p["id"], []) for p in pasto]
    malas = fechas_dudosas(series)
    duda = a_confirmar(series, malas)
    if duda:
        malas = malas | {duda}
    todos = [{"id": p["id"], "n": f"{p['nombre'].replace('Potrero ', '', 1)} ({p['parcela']})", "px": d["px"][p["id"]],
              "a": analizar(s, hoy, malas)} for p, s in zip(pasto, series)]
    vis = [x for x in todos if x["a"]["fecha"] and dias(x["a"]["fecha"], hoy) <= 7]
    no = [x for x in todos if x not in vis]
    ult = max((x["a"]["fecha"] or "" for x in todos), default="")

    def g(e):
        return [x for x in vis if x["a"]["estado"] == e]

    def md(x):
        return statistics.median(x["a"]["anios"].values())
    fin = {"t": "Cómo leerlo", "p": ["Este informe mira el color del campo desde el satélite. No mide cuántos kilos de pasto hay "
                                     "ni distingue el pasto de los yuyos."], "l": []}
    if not vis:
        p = ["Esta semana hubo nubes, no hay dato nuevo."] + ([f"La última imagen buena es del {dm(ult)}."] if ult else [])
        return [{"t": "En pocas palabras", "p": p, "l": []}, fin]
    p = []
    con = [x for x in vis if len(x["a"]["anios"]) >= 3]
    if con:
        dif = sum(x["px"] * (x["a"]["valor"] - md(x)) for x in con) / sum(x["px"] for x in con)
        como = "parecido a" if abs(dif) < .05 else ("bastante " if abs(dif) >= .15 else "") + ("más verde que" if dif > 0 else "menos verde que")
        p.append(f"En general, el campo está {como} otros años para esta fecha.")
    ir, bien = sum(len(g(e)) for e in ("bajon", "cayendo", "abajo")), len(g("mejor")) + len(g("arriba"))
    p.append((f"Hay {ir} {'potreros' if ir > 1 else 'potrero'} para ir a mirar" if ir else "No hay ningún potrero que preocupe")
             + (f" y {bien} que {'se destacan' if bien > 1 else 'se destaca'} por lo verde." if bien else "."))
    p.append(f"La última imagen buena es del {dm(ult)}.")
    if duda:
        p.append(f"La imagen del {dm(duda)} parece tener nube fina. Hay que esperar a la próxima para confirmar.")
    b = [{"t": "En pocas palabras", "p": p, "l": []}]

    def bloque(e, titulo, intro, texto, clave_orden):
        x = sorted(g(e), key=clave_orden)
        if x:
            b.append({"e": e, "t": titulo, "p": [intro] if intro else [], "l": [[y["id"], y["n"], texto(y["a"], y)] for y in x]})

    def baja(a, _):
        w, z = palabra(a["antes"]), palabra(a["valor"])
        return f"bajó bastante en el último mes, aunque sigue {z}." if w == z else f"en el último mes pasó de {w} a {z}."

    def cae(a, _):
        w, z = palabra(a["desde"]), palabra(a["valor"])
        return f"hace {a['dias']} días que baja" + (f", aunque sigue {z}." if w == z else f". Estaba {w} y ahora está {z}.")

    def flojo(a, x):
        w, z = palabra(md(x)), palabra(a["valor"])
        return f"está {z}, menos que lo habitual." if w == z else f"está {z}. Lo habitual es que esté {w}."
    bloque("bajon", "Perdieron el verde de golpe", "Si los pastorearon o los cortaron, es normal. Si no, conviene ir a verlos.",
           baja, lambda x: x["a"]["valor"] - x["a"]["antes"])
    bloque("cayendo", "Se vienen apagando de a poco", "Fijate si tienen hacienda, si les falta agua o si el pasto se está secando.",
           cae, lambda x: x["a"]["valor"] - x["a"]["desde"])
    bloque("abajo", "Más flojos que todos los años", "Para esta fecha suelen estar mejor.", flojo, lambda x: x["a"]["valor"] - md(x))
    bloque("mejor", "En su mejor momento del año", "Buen momento para ir a verlos y decidir.",
           lambda a, _: f"está {palabra(a['valor'])}.", lambda x: -x["a"]["valor"])
    bloque("arriba", "Más verdes que todos los años", "",
           lambda a, _: f"está {palabra(a['valor'])}, más que en esta fecha de cualquier año anterior.", lambda x: md(x) - x["a"]["valor"])
    nor = g("normal")
    if nor:
        filas = [[None, w[0].upper() + w[1:], ", ".join(x["n"] for x in nor if palabra(x["a"]["valor"]) == w) + "."]
                 for w in ("muy verde", "verde", "verde a medias", "poco verde", "casi sin verde")]
        b.append({"e": "normal", "t": "El resto, sin cambios importantes" if ir or bien else "Cómo está cada uno", "p": [],
                  "l": [f for f in filas if f[2] != "."]})
    if no:
        b.append({"e": "sin_dato", "t": "No se pudieron ver esta semana",
                  "p": ["Los taparon las nubes o la sombra: " + ", ".join(x["n"] for x in no) + "."], "l": []})
    return b + [fin]


def resumen(campo, d, hoy, enlace=""):
    t = [f"Informe del campo, {dm(hoy)}"]
    for b in informe(campo, d, hoy):
        t += ["", b["t"].upper(), *b["p"], *(f"- {x[1]}: {x[2]}" for x in b["l"])]
    return "\n".join(t + (["", "Ver el mapa: " + enlace] if enlace else []))


# ---------- avisos ----------
def mandar_mail(texto):
    m = EmailMessage()
    m["Subject"] = texto.splitlines()[0]
    m["From"] = os.environ["GMAIL_USUARIO"]
    m["To"] = os.environ["MAIL_DESTINO"]
    m.set_content(texto)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ssl.create_default_context(), timeout=60) as s:
        s.login(os.environ["GMAIL_USUARIO"], os.environ["GMAIL_CLAVE_APP"].replace(" ", ""))
        s.send_message(m)


def mandar_whatsapp(texto):
    q = urllib.parse.urlencode({"phone": os.environ["WHATSAPP_TELEFONO"], "apikey": os.environ["WHATSAPP_CLAVE"], "text": texto})
    with urllib.request.urlopen("https://api.callmebot.com/whatsapp.php?" + q, timeout=90) as r:
        if r.status != 200:
            raise RuntimeError("respuesta inesperada")


CANALES = {"mail": (mandar_mail, ("GMAIL_USUARIO", "GMAIL_CLAVE_APP", "MAIL_DESTINO")),
           "whatsapp": (mandar_whatsapp, ("WHATSAPP_TELEFONO", "WHATSAPP_CLAVE"))}


def avisar(ya=False, hoy=None):
    """Una vez por semana y por canal. Si un canal falla, se reintenta al otro dia.
    El registro de GitHub Actions es publico: aca nunca se imprime el texto, el telefono ni el mail."""
    hoy = hoy or date.today()
    semana = "{}-S{:02d}".format(*hoy.isocalendar()[:2])
    arch = DATOS / "aviso.json"
    hecho = json.loads(arch.read_text()) if arch.exists() else {}
    k = clave()
    campo = descifrar((DATOS / "campo.enc").read_text(), k, "campo")
    d = json.loads((DATOS / "ndvi.json").read_text())
    pagina = os.environ.get("PAGINA_URL", "").strip()
    if not pagina and "/" in os.environ.get("GITHUB_REPOSITORY", ""):
        pagina = "https://{}.github.io/{}/".format(*os.environ["GITHUB_REPOSITORY"].split("/"))
    activos, fallas = 0, []
    for canal, (mandar, pide) in CANALES.items():
        if not all(os.environ.get(x, "").strip() for x in pide):
            print(f"{canal}: sin configurar.")
            continue
        activos += 1
        if hecho.get(canal) == semana and not ya:
            print(f"{canal}: ya se mando esta semana.")
            continue
        # WhatsApp pasa por un servicio de terceros: ese enlace va sin la clave.
        enlace = pagina + ("#k=" + os.environ["CLAVE_CAMPO"].strip() if pagina and canal == "mail" else "")
        try:
            mandar(resumen(campo, d, hoy.isoformat(), enlace))
            hecho[canal] = semana
            print(f"{canal}: enviado.")
        except Exception as ex:
            fallas.append(canal)
            print(f"{canal}: no se pudo mandar ({type(ex).__name__}).")
    arch.write_text(json.dumps(hecho))
    if fallas:
        sys.exit("Fallo: " + ", ".join(fallas))
    if ya and not activos:
        sys.exit("No hay ningun canal configurado.")


if __name__ == "__main__":
    orden = sys.argv[1] if len(sys.argv) > 1 else ""
    if orden == "actualizar":
        actualizar()
    elif orden == "avisar":
        avisar("--ya" in sys.argv)
    elif orden == "mensaje":
        if os.environ.get("GITHUB_ACTIONS"):
            sys.exit("El registro de Actions es publico: el resumen no se muestra ahi.")
        c = descifrar((DATOS / "campo.enc").read_text(), clave(), "campo")
        print(resumen(c, json.loads((DATOS / "ndvi.json").read_text()), date.today().isoformat()))
    else:
        sys.exit(__doc__)
