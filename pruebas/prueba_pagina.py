"""Recorrido completo en Chromium. Usa potreros inventados y necesita internet.
   pip install playwright && playwright install chromium && python pruebas/prueba_pagina.py [archivos.kmz ...]"""
import base64, functools, http.server, json, os, re, sys, tempfile, threading, time
from pathlib import Path
from playwright.sync_api import sync_playwright, expect
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import ndvi

HOJA = Path(tempfile.mkdtemp())
def cuadro(x, y, d=.003): return [[x, y], [x + d, y], [x + d, y - d], [x, y - d], [x, y]]
def geo(*f): return json.dumps({"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {"name": n}, "geometry": {"type": "Polygon", "coordinates": [c]}} for n, c in f]})
(HOJA / "bueno.geojson").write_text(geo(("Potrero 1", cuadro(-63.03, -40.82)), ("Potrero 2", cuadro(-63.026, -40.82)), ("<img src=x onerror=window.hack=1>", cuadro(-63.03, -40.824))))
al_reves = [[b, a] for a, b in cuadro(-63.03, -40.82)]
mono = [[-63.03, -40.82], [-63.02, -40.83], [-63.02, -40.82], [-63.03, -40.83], [-63.03, -40.82]]
(HOJA / "raros.geojson").write_text(geo(("Invertido", al_reves), ("Abierto", cuadro(-63.02, -40.82)[:-1]), ("Cruzado", mono), ("Europa", cuadro(2, 48)), ("Repetido", cuadro(-63.02, -40.82))))
(HOJA / "roto.kmz").write_bytes(b"no soy un zip")

manejador = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(ndvi.RAIZ))
http.server.SimpleHTTPRequestHandler.log_message = lambda *a: None
srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), manejador)
threading.Thread(target=srv.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{srv.server_port}/index.html"

with sync_playwright() as p:
    nav = p.chromium.launch(proxy={"server": os.environ["HTTPS_PROXY"], "bypass": "127.0.0.1"} if os.environ.get("HTTPS_PROXY") else None)
    ctx = nav.new_context(viewport={"width": 360, "height": 740}, ignore_https_errors=bool(os.environ.get("HTTPS_PROXY")), accept_downloads=True)
    g = ctx.new_page(); errores = []
    g.on("pageerror", lambda e: errores.append(str(e)))
    cabe = lambda donde: (print("  entra en 360 px:", donde), g.evaluate("document.documentElement.scrollWidth<=innerWidth") or sys.exit("se desborda en " + donde))

    g.goto(URL); expect(g.locator("#s-vacio")).to_be_visible(); cabe("pantalla vacia")
    g.goto(URL + "#k=" + "A" * 43); g.reload(); expect(g.get_by_role("alert")).to_contain_text("clave no abre"); print("clave equivocada: avisa")

    g.set_input_files("#arch-campo", [HOJA / "raros.geojson", HOJA / "roto.kmz"])
    d = g.locator("#dlg"); expect(d).to_contain_text("KMZ está dañado")
    for t in ("venían al revés", "No estaba cerrado", "se cruza a sí mismo", "fuera de la Argentina", "Está repetido"): expect(d).to_contain_text(t)
    assert g.evaluate("JSON.parse(localStorage['ndvi-potreros']).local") is None; cabe("vista previa")
    print("importacion con errores: los explica y no guarda nada"); d.get_by_role("button", name="Cancelar").click()

    archivos = sys.argv[1:] or [HOJA / "bueno.geojson"]
    g.set_input_files("#arch-campo", archivos); t = time.time(); g.locator("#b-ok").click()
    g.wait_for_selector("#dlg", state="hidden", timeout=240000); expect(g.locator("#s-mapa")).to_be_visible()
    seg = time.time() - t; e = g.evaluate("JSON.parse(localStorage['ndvi-potreros'])"); n = len(e["local"]["d"]["escenas"])
    print(f"12 meses calculados en el navegador: {n} pasadas en {seg:.0f} s"); assert n > 50; cabe("resultado")
    assert not g.evaluate("window.hack"), "se ejecuto HTML de un nombre"
    if len(sys.argv) > 1:
        real = json.loads((ndvi.DATOS / "ndvi.json").read_text()); campo = ndvi.descifrar((ndvi.DATOS / "campo.enc").read_text(), ndvi.clave(), "campo")
        ids = {(q["parcela"], json.dumps(q["anillos"][0][0])): q["id"] for q in campo["potreros"]}; dif = []
        for q in e["local"]["campo"]["potreros"]:
            i = ids[(q["parcela"], json.dumps([round(v, 7) for v in q["anillos"][0][0]]))]; m = {r[0]: r for r in real["series"][i]}
            dif += [abs(r[1] - m[r[0]][1]) for r in e["local"]["d"]["series"][q["id"]] if r[1] is not None and r[0] in m and m[r[0]][1] is not None]
        print(f"navegador contra Python: {len(dif)} mediciones, diferencia maxima {max(dif):.5f}"); assert max(dif) < .002
    g.reload(); expect(g.locator("#mapa .p").first).to_be_visible(); print("al recargar, los datos siguen")

    g.locator("#b-conf").click(); cabe("configuracion")
    with g.expect_download() as b: g.locator("#b-exp").click()
    copia = HOJA / "copia.json"; b.value.save_as(copia); o = json.loads(copia.read_text()); assert "clave" not in o["datos"]
    antes = g.evaluate("JSON.stringify(JSON.parse(localStorage['ndvi-potreros']).local)")
    g.evaluate("localStorage.clear()"); g.goto("about:blank"); g.goto(URL); expect(g.locator("#s-vacio")).to_be_visible()
    g.set_input_files("#arch-back", copia); g.locator("#b-rec").click(); expect(g.locator("#s-mapa")).to_be_visible()
    assert antes == g.evaluate("JSON.stringify(JSON.parse(localStorage['ndvi-potreros']).local)"); print("copia de seguridad: vuelve identica")
    viejo = {**o, "datos": {k: v for k, v in o["datos"].items() if k != "version"}}; copia.write_text(json.dumps(viejo))
    g.set_input_files("#arch-back", copia); expect(g.locator("#b-rec")).to_be_visible(); g.keyboard.press("Escape"); print("copia de una version anterior: migra")
    copia.write_text('{"a":1}'); g.set_input_files("#arch-back", copia); expect(d).to_contain_text("no es una copia"); g.keyboard.press("Escape")

    g.evaluate("localStorage['ndvi-potreros']='{roto'"); g.reload(); expect(g.locator("#avisos")).to_contain_text("copia aparte")
    assert g.evaluate("Object.keys(localStorage).some(k=>k.includes('corrupto'))"); print("datos rotos: los aparta y avisa")
    ctx.route(re.compile("jsdelivr"), lambda r: r.abort()); g.set_input_files("#arch-campo", HOJA / "bueno.geojson"); g.locator("#b-ok").click()
    expect(d).to_contain_text("No se pudo cargar el lector"); print("sin la libreria: avisa y deja reintentar")
    assert not errores, errores
    nav.close(); print("TODO BIEN")
