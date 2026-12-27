"""python -m unittest discover pruebas   (la comparacion con la pagina necesita Node)"""
import json, os, random, re, shutil, subprocess, sys, tempfile, unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock
import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import ndvi

CUADRO = [[(1000, 2000), (1200, 2000), (1200, 1800), (1000, 1800), (1000, 2000)]]
B = {"raster:bands": [{"scale": 0.0001, "offset": -0.1}]}
HOY = "2026-12-27"


def serie(valores, fin=HOY, paso=5):
    f = date.fromisoformat(fin)
    return [[(f - timedelta(days=paso * (len(valores) - 1 - i))).isoformat(), v, 100, 0, 0] for i, v in enumerate(valores)]


class Calculo(unittest.TestCase):
    def test_ndvi_conocido(self):  # rojo 0,10 y nir 0,30 dan 0,5
        r, n = np.full((2, 2), 2000, "uint16"), np.full((2, 2), 4000, "uint16")
        self.assertAlmostEqual(ndvi.indice(r, n, (.0001, -.1), (.0001, -.1))[0, 0], .5)

    def test_offset_ya_aplicado_no_se_repite(self):
        self.assertEqual(ndvi.escala(B, {}), (.0001, -.1))
        self.assertEqual(ndvi.escala(B, {"earthsearch:boa_offset_applied": False}), (.0001, -.1))
        self.assertEqual(ndvi.escala(B, {"earthsearch:boa_offset_applied": True}), (.0001, 0))

    def test_sin_escala_falla(self):
        with self.assertRaises(ValueError):
            ndvi.escala({}, {})

    def test_metadato_mentiroso(self):  # octubre de 2022
        scl = np.full((30, 30), 4)
        self.assertTrue(ndvi.offset_de_mas(np.full((30, 30), 400), scl, (.0001, -.1)))
        self.assertFalse(ndvi.offset_de_mas(np.full((30, 30), 1400), scl, (.0001, -.1)))
        self.assertFalse(ndvi.offset_de_mas(np.full((30, 30), 400), scl, (.0001, 0)))

    def test_sin_dato_no_es_cero(self):
        self.assertTrue(np.isnan(ndvi.indice(np.array([[0]]), np.array([[3000]]), (.0001, 0), (.0001, 0))[0, 0]))

    def test_mascara_descarta_borde(self):
        self.assertEqual(ndvi.mascara(CUADRO, 960, 2040, 30, 30, 0).sum(), 400)
        self.assertEqual(ndvi.mascara(CUADRO, 960, 2040, 30, 30).sum(), 18 * 18)

    def test_nubes_40_por_ciento(self):
        v, m = np.full((10, 10), .6), np.ones((10, 10), bool)
        scl = np.full(100, 4); scl[:40] = 9
        self.assertEqual(ndvi.resumir(v, scl.reshape(10, 10), m), [.6, 60, 40, 0])
        scl[40] = 3
        self.assertEqual(ndvi.resumir(v, scl.reshape(10, 10), m), [None, 59, 41, 0])

    def test_nube_no_entra_en_el_promedio(self):
        v = np.full((10, 10), .6); v[0] = 0
        scl = np.full((10, 10), 4); scl[0] = 8
        self.assertEqual(ndvi.resumir(v, scl, np.ones((10, 10), bool))[0], .6)


class Analisis(unittest.TestCase):
    def test_cae_tres_pasadas(self):
        a = ndvi.analizar(serie([.6, .6, .55, .5, .45]), HOY)
        self.assertEqual((a["estado"], a["pasos"], a["dias"]), ("cayendo", 3, 15))

    def test_dos_bajas_no_alcanzan(self):
        self.assertEqual(ndvi.analizar(serie([.6, .6, .57, .54]), HOY)["estado"], "normal")

    def test_nube_no_cuenta_como_caida(self):
        s = serie([.6, .6, .6, None, None, None])
        a = ndvi.analizar(s, HOY)
        self.assertEqual((a["estado"], a["fecha"]), ("normal", s[2][0]))

    def test_sin_dato_viejo(self):
        self.assertEqual(ndvi.analizar(serie([.6] * 5, "2026-11-30"), HOY)["estado"], "sin_dato")
        self.assertEqual(ndvi.analizar([], HOY)["estado"], "sin_dato")

    def test_contra_su_propia_historia(self):
        h = [r for a in range(2020, 2026) for r in serie([.5, .5, .5], f"{a}-12-28")]
        self.assertEqual(ndvi.analizar(h + serie([.3, .3, .3]), HOY)["estado"], "abajo")
        self.assertEqual(ndvi.analizar(h + serie([.7, .7, .7]), HOY)["estado"], "arriba")

    def test_bajon(self):
        self.assertEqual(ndvi.analizar(serie([.8, .8, .4]), HOY)["estado"], "bajon")

    def test_salto_de_todos_juntos_se_descarta(self):
        ss = [serie([.6, .6, .6, .3, .6, .6]) for _ in range(8)]
        self.assertEqual(ndvi.fechas_dudosas(ss), {ss[0][3][0]})
        solo = [serie([.6] * 6) for _ in range(7)] + [serie([.6, .6, .6, .3, .6, .6])]
        self.assertEqual(ndvi.fechas_dudosas(solo), set())

    def test_ultima_caida_general_espera(self):
        ss = [serie([.6, .6, .6, .3]) for _ in range(8)]
        self.assertEqual(ndvi.a_confirmar(ss, set()), HOY)


class Mensaje(unittest.TestCase):
    def datos(self, s, n=6):
        c = {"potreros": [{"id": f"p{i:02}", "parcela": "X 1", "nombre": f"Potrero {i}", "tipo": "pasto"} for i in range(n)]}
        return c, {"px": {p["id"]: 100 for p in c["potreros"]}, "series": {p["id"]: s for p in c["potreros"]}}

    def test_semana_nublada(self):
        t = ndvi.resumen(*self.datos(serie([.6, .6, .6, None, None])), HOY)
        self.assertIn("Esta semana hubo nubes, no hay dato nuevo.", t)
        self.assertNotIn("baja", t)

    def test_enlace_y_caida(self):
        t = ndvi.resumen(*self.datos(serie([.6, .57, .54, .51])), HOY, "https://x/#k=1")
        self.assertIn("hace 15 días que baja. Estaba verde y ahora está verde a medias.", t)
        self.assertTrue(t.endswith("https://x/#k=1"))


class Avisos(unittest.TestCase):
    def test_una_vez_por_semana_y_sin_clave_por_whatsapp(self):
        mandados = []
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(ndvi, "DATOS", Path(tmp)):
            k = "A" * 43
            env = {"CLAVE_CAMPO": k, "PAGINA_URL": "https://x.github.io/y/", "GMAIL_USUARIO": "a", "GMAIL_CLAVE_APP": "b",
                   "MAIL_DESTINO": "c", "WHATSAPP_TELEFONO": "1", "WHATSAPP_CLAVE": "2"}
            c, d = Mensaje().datos(serie([.6] * 4))
            with mock.patch.dict(os.environ, env):
                (Path(tmp) / "campo.enc").write_text(ndvi.cifrar(c, ndvi.clave(), "campo"))
                (Path(tmp) / "ndvi.json").write_text(json.dumps(d))
                can = {n: ((lambda t, n=n: mandados.append((n, t))), v[1]) for n, v in ndvi.CANALES.items()}
                with mock.patch.object(ndvi, "CANALES", can), mock.patch("builtins.print") as pr:
                    ndvi.avisar(hoy=date(2026, 12, 28)); ndvi.avisar(hoy=date(2026, 12, 30))
                    self.assertEqual([n for n, _ in mandados], ["mail", "whatsapp"])
                    ndvi.avisar(hoy=date(2027, 1, 4))
                    self.assertEqual(len(mandados), 4)
                    self.assertNotIn("Potrero", str(pr.mock_calls)); self.assertNotIn(k, str(pr.mock_calls))
        self.assertIn(k, mandados[0][1]); self.assertNotIn(k, mandados[1][1])

    def test_cifrado_detecta_cambios(self):
        k = b"1" * 32
        t = json.loads(ndvi.cifrar({"a": 1}, k, "campo"))
        self.assertEqual(ndvi.descifrar(json.dumps(t), k, "campo"), {"a": 1})
        for kk, n in ((b"2" * 32, "campo"), (k, "mapa")):
            with self.assertRaises(Exception):
                ndvi.descifrar(json.dumps(t), kk, n)


@unittest.skipUnless(shutil.which("node"), "sin Node")
class PaginaIgualQuePython(unittest.TestCase):
    """La pagina y el script tienen las mismas reglas escritas dos veces: aca se comprueba que coinciden."""
    def test_iguales(self):
        rnd, rng = random.Random(7), np.random.default_rng(7)
        real = json.loads((ndvi.DATOS / "ndvi.json").read_text())
        ss = [s for i, s in real["series"].items() if real["px"].get(i, 0) >= 150]
        cortes = ["2019-08-01", "2021-08-04", "2021-08-10", "2022-10-20", "2024-02-29", "2026-03-13", "2026-12-27"]
        ani = [[[1000 + rnd.random() * 300, 2000 - rnd.random() * 300] for _ in range(6)]]; ani[0].append(ani[0][0])
        r, n, scl = rng.integers(0, 6000, 900), rng.integers(0, 9000, 900), rng.integers(0, 12, 900)
        m = ndvi.mascara(ani, 960, 2040, 30, 30)
        v = ndvi.indice(r.reshape(30, 30), n.reshape(30, 30), (.0001, -.1), (.0001, -.1))
        puntos = [[-63.0, -40.8], [-58.4, -34.6], [-66.1, -24.2]]
        from rasterio.warp import transform
        utm = [[c[0] for c in transform(4326, e, [p[0]], [p[1]])] for p, e in zip(puntos, (32720, 32721, 32719))]
        py = {"m": m.ravel().astype(int).tolist(), "res": ndvi.resumir(v, scl.reshape(30, 30), m), "an": []}
        for h in cortes:
            x = [[q for q in s if q[0] <= h] for s in ss]
            malas = ndvi.fechas_dudosas(x); du = ndvi.a_confirmar(x, malas)
            py["an"].append([sorted(malas), du, [ndvi.analizar(s, h, malas | {du}) for s in x]])
        js = re.search(r"<script>(.*?)</script>", (ndvi.RAIZ / "index.html").read_text(), re.S)[1].split("/* ===== 5. Render")[0].replace("$=id=>document.getElementById(id)", "$=null")
        campo = {"potreros": [{"id": i, "nombre": f"Potrero {n}", "parcela": "X 1", "tipo": "pasto"} for n, i in enumerate(real["series"], 1)]}
        dd = [{"px": real["px"], "series": {i: [q for q in s if q[0] <= h] for i, s in real["series"].items()}} for h in cortes]
        ent = json.dumps(dict(campo=campo, dd=dd, ss=ss, cortes=cortes, ani=ani, r=r.tolist(), n=n.tolist(), scl=scl.tolist(), puntos=puntos))
        js += ";const E=" + ent + """;const m=mascara(E.ani,960,2040,30,30),v=indice(E.r,E.n,[.0001,-.1],[.0001,-.1]);
        console.log(JSON.stringify({m:[...m],res:resumir(v,E.scl,m),an:E.cortes.map(h=>{const x=E.ss.map(s=>s.filter(q=>q[0]<=h)),ma=fechasDudosas(x),du=aConfirmar(x,ma);
        return [[...ma].sort(),du,x.map(s=>analizar(s,h,new Set([...ma,du])))]}),inf:E.cortes.map((h,i)=>textoInforme(informe(E.campo,E.dd[i],h),h)),utm:E.puntos.map((p,i)=>utm(...p,[32720,32721,32719][i]))}))"""
        with tempfile.NamedTemporaryFile("w", suffix=".js") as f:
            f.write(js); f.flush()
            o = json.loads(subprocess.run(["node", f.name], capture_output=True, text=True, check=True).stdout)
        for x, h, a in zip(dd, cortes, o["inf"]):
            self.assertEqual(a, ndvi.resumen(campo, x, h))
        self.assertEqual(o["m"], py["m"]); self.assertEqual(o["res"][1:], py["res"][1:])
        for a, b in zip(o["utm"], utm):
            self.assertLess(max(abs(a[0] - b[0]), abs(a[1] - b[1])), .01)
        for a, b, h in zip(o["an"], py["an"], cortes):
            self.assertEqual(a[:2], b[:2], h)
            for x, y in zip(a[2], b[2]):
                self.assertEqual({k: x[k] for k in ("estado", "fecha", "valor")}, {k: y[k] for k in ("estado", "fecha", "valor")})
                for k in y["anios"]:
                    self.assertAlmostEqual(x["anios"][k], y["anios"][k], delta=.00011)


if __name__ == "__main__":
    unittest.main()
