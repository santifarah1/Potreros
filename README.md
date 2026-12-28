# Verdor de los potreros

Sigue el pasto de cada potrero con imágenes gratuitas de Sentinel-2. Todos los días busca pasadas nuevas, actualiza la página y, una vez por semana, manda un resumen. No tiene costo si el repositorio es público.

## Qué se publica y qué no
- **Público:** la página y los números, con códigos (p01, p02...).
- **Cifrado:** la ubicación, los nombres y la foto del campo. Se abren solo con la clave.
- **Nunca subir:** la clave, ni los KMZ o KML originales.

## Ponerlo en marcha
1. En GitHub, creá un repositorio **público** y vacío. Elegí un nombre que no diga dónde queda el campo, por ejemplo `verdor`. La rama tiene que llamarse `main`.
2. Entrá en **Settings → Secrets and variables → Actions → New repository secret** y cargá:

| Secreto | Qué va | Obligatorio |
|---|---|---|
| `CLAVE_CAMPO` | La clave que viene en el archivo aparte | Sí |
| `GMAIL_USUARIO` | El Gmail que manda el resumen | Para el mail |
| `GMAIL_CLAVE_APP` | Contraseña de aplicación de ese Gmail (paso 5) | Para el mail |
| `MAIL_DESTINO` | Quién lo recibe. Varios, separados por coma | Para el mail |
| `WHATSAPP_TELEFONO` | Teléfono con código de país, por ejemplo +549... | Para WhatsApp |
| `WHATSAPP_CLAVE` | La clave que manda el bot (paso 6) | Para WhatsApp |

3. En **Settings → Pages → Source**, elegí **GitHub Actions**.
4. En la portada del repositorio, tocá **uploading an existing file** y arrastrá **todo lo que hay adentro** de esta carpeta, incluida `.github`. Tocá **Commit changes**. En la pestaña **Actions** vas a ver la corrida: cuando termina en verde, la página está en `https://TU-USUARIO.github.io/NOMBRE/`.
5. **Gmail:** en la cuenta que manda, activá la verificación en dos pasos y después creá la contraseña en https://myaccount.google.com/apppasswords. No es la contraseña normal del correo.
6. **WhatsApp (opcional):** seguí los pasos de https://www.callmebot.com/blog/free-api-whatsapp-messages/ desde el teléfono que va a recibir el mensaje. Es un servicio gratuito de terceros, no de WhatsApp: puede ver el texto del resumen y puede fallar. El mail queda como respaldo.
7. **Probar el aviso:** **Actions → Verdor de los potreros → Run workflow**, marcá "Mandar el resumen ahora".

## Horarios
Corre todos los días a las 8:37, con un respaldo a las 11:07 (hora de Argentina). El informe sale una sola vez por semana, en la primera corrida que funcione desde el lunes. GitHub puede atrasar las corridas.

## El enlace para abrir la página
`https://TU-USUARIO.github.io/NOMBRE/#k=CLAVE`

Se abre una vez con el enlace completo y se guarda en favoritos. Quien tenga ese enlace ve el campo. El mail semanal lo incluye; el WhatsApp va sin la clave.

## Si cambian los potreros
1. En la página: **Configuración → Cargar potreros**, elegí los archivos nuevos y revisá la vista previa.
2. **Configuración → Preparar potreros para el aviso automático**. Baja `campo.enc`.
3. Subilo a la carpeta `datos` del repositorio, encima del anterior. La historia desde 2019 se recalcula sola en la corrida siguiente.

## Cómo decide
- Usa solo píxeles de vegetación o suelo a más de 10 m del alambrado. Con menos del 60% limpio, es "sin dato".
- **Cayendo:** 3 pasadas buenas seguidas para abajo y 6 puntos o más en total.
- **Bajó fuerte:** 20 puntos o más en 30 días. Puede ser pastoreo o corte.
- **Mejor momento:** a 2 puntos o menos del máximo de los últimos 12 meses.
- **Más bajo o más verde que todos los años:** contra la misma fecha, 12 días para cada lado, con 4 años o más.
- Si casi todos los potreros saltan juntos y vuelven, descarta la imagen. Si todo cae en la última pasada, espera a la siguiente.

El informe usa palabras: casi sin verde (menos de 20), poco verde (20 a 34), verde a medias (35 a 54), verde (55 a 74) y muy verde (75 o más). El texto es el mismo en la página y en el mail.

El verdor es el NDVI por 100. No mide kilos de pasto ni distingue pasto de maleza.

## Pruebas
- `python -m unittest discover pruebas`
- `python pruebas/prueba_pagina.py` (necesita Playwright e internet)

Contiene datos modificados de Copernicus Sentinel, a través de Earth Search de Element 84.
