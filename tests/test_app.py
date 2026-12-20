# SPDX-License-Identifier: GPL-3.0-or-later
# CestaOLA · Code por Hombrelobo
"""Prueba de extremo a extremo:  python -m pytest -q   (o  python tests/test_app.py)"""
import io
import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PIL import Image  # noqa: E402

from cestaola import create_app  # noqa: E402


def _csrf(html):
    return re.search(r'name="_csrf" value="([^"]+)"', html).group(1)


def _foto():
    b = io.BytesIO()
    Image.new("RGB", (1200, 900), (180, 40, 50)).save(b, "JPEG")
    b.seek(0)
    return b


def test_flujo_completo():
    tmp = tempfile.mkdtemp()
    app = create_app({"DATA_DIR": tmp, "ADMIN_PASSWORD": "secreta", "SECRET_KEY": "x",
                      "SESSION_COOKIE_SECURE": False, "TESTING": True})
    c = app.test_client()

    r = c.get("/")
    assert r.status_code == 200
    assert "Versión " + open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "VERSION")).read().strip() in r.text
    tok = _csrf(r.text)

    # Telegram: se capturan los envíos en lugar de llamar a la API
    from cestaola import telegram as tg
    enviados = []
    tg.enviar_en_segundo_plano = lambda token, chats, texto: enviados.append((token, chats, texto))
    tg._llamar = lambda token, metodo, datos=None, timeout=8: (
        {"ok": True, "result": {"username": "cesta_bot"}} if metodo == "getMe" else
        {"ok": True, "result": [{"message": {"chat": {"id": 111, "type": "private", "first_name": "Ana"}}},
                                {"my_chat_member": {"chat": {"id": -222, "type": "group", "title": "Organizadores"}}}]}
        if metodo == "getUpdates" else {"ok": True})

    # sin CSRF -> 400
    assert c.post("/participar", data={"nombre": "X"}).status_code == 400

    # login admin
    assert c.post("/admin/login", data={"_csrf": tok, "clave": "mala"}).status_code == 200
    r = c.post("/admin/login", data={"_csrf": tok, "clave": "secreta"})
    assert r.status_code == 302
    tok = _csrf(c.get("/admin").text)

    # ajustes y lote con foto
    r = c.post("/admin/ajustes", data={"_csrf": tok, "precio": "2,50", "titulo": "Cesta OLA 2026",
                                        "texto": "Hola", "bizum_nombre": ["Ana", "Pedro", ""],
                                        "bizum_tel": ["600 111 222", "611 222 333", ""],
                                        "mano_nombre": ["Luis", "Marta", ""], "fecha_sorteo": "19 dic",
                                        "prefijo": "ola", "max_por_compra": "40"})
    assert r.status_code == 302
    r = c.post("/admin/premios/nuevo", data={"_csrf": tok, "nombre": "Cesta ibérica",
                                              "descripcion": "Jamón\nQueso", "precio": "85,90",
                                              "foto": (_foto(), "cesta.jpg")},
               content_type="multipart/form-data")
    assert r.status_code == 302
    c.post("/admin/premios/nuevo", data={"_csrf": tok, "nombre": "Vino", "precio": "20"})
    assert len(os.listdir(os.path.join(tmp, "fotos"))) == 1
    # duplicar un lote: copia con su propia foto, al final de la lista
    n_fotos = len(os.listdir(os.path.join(tmp, "fotos")))
    r = c.post("/admin/premios/1/duplicar", data={"_csrf": tok, "copias": "2"}, follow_redirects=True)
    assert "duplicado 2 veces" in r.text and r.text.count("Cesta ibérica") >= 3
    assert len(os.listdir(os.path.join(tmp, "fotos"))) == n_fotos + 2
    c.post("/admin/premios/4", data={"_csrf": tok, "accion": "borrar"})
    c.post("/admin/premios/3", data={"_csrf": tok, "accion": "borrar"})
    assert len(os.listdir(os.path.join(tmp, "fotos"))) == n_fotos      # la foto del original sigue
    assert c.get("/admin/premios/1").status_code == 200
    c.get("/admin/salir")

    # compra pública con Bizum
    pub = app.test_client()
    tok = _csrf(pub.get("/").text)
    c.post("/admin/login", data={"_csrf": _csrf(c.get('/admin/login').text), "clave": "secreta"})
    ta = _csrf(c.get("/admin/ajustes").text)
    c.post("/admin/ajustes", data={"_csrf": ta, "precio": "2,50", "titulo": "Cesta OLA 2026", "prefijo": "ola",
                                   "max_por_compra": "40", "bizum_nombre": ["Ana", "Pedro"],
                                   "bizum_tel": ["600 111 222", "611 222 333"], "mano_nombre": ["Luis", "Marta"]})
    r = c.post("/admin/ajustes", data={"_csrf": ta, "accion": "tg_detectar"}, follow_redirects=True)
    assert "Falta el token" in r.text
    # el token se escribe y se pulsa Detectar directamente (sin guardar antes)
    r = c.post("/admin/ajustes", data={"_csrf": ta, "accion": "tg_detectar", "telegram_token": "123:abc",
                                       "telegram_chats": ""}, follow_redirects=True)
    assert "Organizadores (group) → -222 (añadido)" in r.text and "Ana (private) → 111" in r.text
    assert 'value="111, -222"' in c.get("/admin/ajustes").text
    r = c.post("/admin/ajustes", data={"_csrf": ta, "accion": "tg_prueba", "telegram_chats": "111, -222"},
               follow_redirects=True)
    assert r.text.count("mensaje enviado") == 2
    # el formulario general no borra los datos de Telegram
    c.post("/admin/ajustes", data={"_csrf": ta, "precio": "2,50", "titulo": "Cesta OLA 2026", "prefijo": "ola",
                                   "max_por_compra": "40", "bizum_nombre": ["Ana", "Pedro"],
                                   "bizum_tel": ["600 111 222", "611 222 333"], "mano_nombre": ["Luis", "Marta"]})
    assert 'value="111, -222"' in c.get("/admin/ajustes").text
    c.get("/admin/salir")
    # sin teléfono no deja reservar
    r = pub.post("/participar", data={"_csrf": tok, "nombre": "Sin Movil", "cantidad": "1", "pago": "mano:0"},
                 follow_redirects=True)
    assert "Escribe tu teléfono" in r.text
    r = pub.post("/participar", data={"_csrf": tok, "nombre": "María José Fernández de la Vega", "telefono": "+34 611 22 33 44",
                                     "cantidad": "3", "pago": "bizum:1"})
    assert r.status_code == 302
    enlace = r.headers["Location"]
    assert len(enviados) == 1 and enviados[0][0] == "123:abc" and enviados[0][1] == "111, -222"
    assert "Nueva reserva OLA-0001" in enviados[0][2] and "a Pedro" in enviados[0][2] and "7,50 €" in enviados[0][2]
    assert "quien=bizum%7CPedro" in enviados[0][2]
    r = pub.get(enlace)
    assert "OLA-0001" in r.text and "7,50 €" in r.text and "611 222 333" in r.text and "a Pedro" in r.text
    token = re.search(r"/mi/([^?\"]+)", enlace).group(1)
    # vuelve con su enlace y compra más
    r = pub.post("/participar", data={"_csrf": tok, "token": token, "cantidad": "2", "pago": "mano:1"})
    assert "a <b>Marta</b>" in pub.get(enlace.split("?")[0]).text
    assert "/mi/" + token in r.headers["Location"]
    r = pub.get(f"/mi/{token}/resguardo/1")
    assert r.data[:4] == b"%PDF"
    assert "resguardo-Maria-Jose-Fernandez-de-la-Vega-OLA-0001.pdf" in r.headers["Content-Disposition"]
    assert "filename*=UTF-8''resguardo-Mar%C3%ADa-Jos%C3%A9-Fern%C3%A1ndez-de-la-Vega-OLA-0001.pdf" in r.headers["Content-Disposition"]
    open(os.path.join(tmp, "resguardo.pdf"), "wb").write(r.data)
    assert pub.get("/mi/otro/resguardo/1").status_code == 404
    # la portada lo reconoce por cookie
    assert "Hola, <b>María José" in pub.get("/").text

    otro = app.test_client()
    t2 = _csrf(otro.get("/").text)
    otro.post("/participar", data={"_csrf": t2, "nombre": "Luis", "telefono": "655443322", "cantidad": "1", "pago": "mano:0"})
    # cambia de forma de pago
    r = pub.post(f"/mi/{token}/cambiar-pago/1", data={"_csrf": tok, "pago": "bizum:0"})
    assert "600 111 222" in pub.get(enlace.split("?")[0]).text

    # admin confirma
    c.post("/admin/login", data={"_csrf": tok if False else _csrf(c.get('/admin/login').text), "clave": "secreta"})
    tok = _csrf(c.get("/admin").text)
    for cid in (1, 2, 3):
        c.post(f"/admin/compra/{cid}/confirmar", data={"_csrf": tok})
    # el móvil del organizador no "se convierte" en el participante al abrir su enlace
    c.get(f"/mi/{token}")
    assert "Hola, <b>" not in c.get("/").text
    # un participante que abre el enlace reenviado de otro sigue siendo él mismo
    otro_tok = re.search(r"/mi/([^/\"?]+)", otro.get("/").text).group(1)
    pub.get(f"/mi/{otro_tok}")
    assert "Hola, <b>María José" in pub.get("/").text
    # al salir del panel se olvida la persona recordada
    assert "cestaola_persona=;" in c.get("/admin/salir").headers.get("Set-Cookie", "")
    c.post("/admin/login", data={"_csrf": _csrf(c.get('/admin/login').text), "clave": "secreta"})
    tok = _csrf(c.get("/admin").text)

    # alta manual -> aviso con resguardo
    c.post("/admin/compra/nueva", data={"_csrf": tok, "nombre": "Josu Etxeberria", "cantidad": "4",
                                        "pago": "mano:0", "confirmada": "1"})
    r = c.get("/admin?estado=todas")
    assert "Descargar resguardo" in r.text and "Josu Etxeberria" in r.text
    m = re.search(r'href="(/mi/[^/]+/resguardo/(\d+))', r.text)
    assert c.get(m.group(1)).data[:4] == b"%PDF"
    assert "Descargar resguardo" not in c.get("/admin?estado=todas").text   # solo se muestra una vez
    r = pub.get(f"/mi/{token}/resguardo")          # resumen de varias reservas
    assert r.data[:4] == b"%PDF" and "Fern%C3%A1ndez-de-la-Vega-resumen.pdf" in r.headers["Content-Disposition"]
    open(os.path.join(tmp, "resguardo-total.pdf"), "wb").write(r.data)
    assert "Resguardo de todo" in pub.get(f"/mi/{token}").text
    assert c.get("/admin").text.count("🔗 Enlace") >= 3
    c.post(f"/admin/compra/{m.group(2)}/borrar", data={"_csrf": tok})
    r = c.get("/admin?estado=confirmado")
    assert r.text.count("Deshacer") == 3
    assert "15,00 €" in r.text  # 6 papeletas x 2,50
    # botón de WhatsApp con el chat de la persona y el enlace al resguardo
    from urllib.parse import unquote
    m = re.search(r'href="(https://wa\.me/34611223344\?text=[^"]+)"', r.text)
    assert m, "falta el botón de WhatsApp"
    texto = unquote(m.group(1).replace("&amp;", "&"))
    assert "Hola María" in texto and "/resguardo/" in texto and "pagado" in texto
    assert "https://wa.me/34655443322" in r.text
    assert "611 22 33 44" in c.get("/admin/exportar.csv").get_data(as_text=True)

    # PDFs
    r = c.get("/admin/papeletas.pdf")
    assert r.status_code == 200 and r.data[:4] == b"%PDF"
    open(os.path.join(tmp, "papeletas.pdf"), "wb").write(r.data)
    assert "no-store" in r.headers["Cache-Control"] and "papeletas-" in r.headers["Content-Disposition"]
    r = c.get("/admin/lotes.pdf")
    assert r.data[:4] == b"%PDF"
    open(os.path.join(tmp, "lotes.pdf"), "wb").write(r.data)
    r = c.get("/admin")
    assert "¿Quién tiene el dinero?" in r.text and "Marta" in r.text

    # sorteo y publicación
    c.post("/admin/sorteo", data={"_csrf": tok, "accion": "ganadores", "ganador_1": "1"})
    c.post("/admin/sorteo", data={"_csrf": tok, "accion": "azar", "premio_id": "2"})
    # entrega: pendiente con lugar (de la lista de Ajustes) y aviso por WhatsApp
    c.post("/admin/ajustes", data={"_csrf": tok, "precio": "2,50", "titulo": "Cesta OLA 2026", "prefijo": "ola",
                                   "max_por_compra": "40", "bizum_nombre": ["Ana", "Pedro"],
                                   "bizum_tel": ["600 111 222", "611 222 333"], "mano_nombre": ["Luis", "Marta"],
                                   "ubicacion": ["Despacho de Ana", "", "Almacén"]})
    assert 'value="Almacén"' in c.get("/admin/ajustes").text
    r = c.get("/admin/sorteo")
    assert "Despacho de Ana</option>" in r.text
    c.post("/admin/sorteo", data={"_csrf": tok, "accion": "ganadores", "ganador_1": "1",
                                  "entrega_1": "pendiente", "guardado_1": "Despacho de Ana"})
    # listado de ganadores con WhatsApp de enhorabuena
    from urllib.parse import unquote as _unq
    r = c.get("/admin/sorteo")
    assert 'id="ganadores"' in r.text
    m = re.search(r'href="(https://wa\.me/34611223344\?text=[^"]+)"', r.text)
    assert m, "falta el WhatsApp del ganador"
    texto = _unq(m.group(1).replace("&amp;", "&"))
    assert "Enhorabuena, María" in texto and "Lote 1: Cesta ibérica" in texto
    assert "Está guardado en: Despacho de Ana" in texto and "Pásate a recogerlo" in texto
    assert "📦 Pendiente · Despacho de Ana" in r.text
    c.post("/admin/sorteo", data={"_csrf": tok, "accion": "entregado", "premio_id": "1"})
    r = c.get("/admin/sorteo")
    texto = _unq(re.search(r'href="(https://wa\.me/34611223344\?text=[^"]+)"', r.text).group(1).replace("&amp;", "&"))
    assert "ya entregado" in texto and "Que lo disfrutes" in texto and "✅ Entregado" in r.text
    c.post("/admin/sorteo", data={"_csrf": tok, "accion": "ganadores", "ganador_1": "1",
                                  "entrega_1": "pendiente", "guardado_1": "Almacén"})
    c.post("/admin/sorteo", data={"_csrf": tok, "accion": "publicar", "valor": "1"})
    assert "Enhorabuena" in pub.get(enlace).text
    assert "Ya tenemos premiados" in pub.get("/").text
    r = pub.get("/")
    assert '<details class="caja-lotes">' in r.text and "lotes</b>" in r.text   # plegada por defecto
    assert '<details class="caja-lotes caja-cuentas">' in r.text
    assert "está guardado en <b>Almacén</b>" in pub.get(enlace).text

    # el formulario de tickets solo ofrece lotes sin ticket (salvo «mostrar todos»)
    r = c.get("/admin/premios")
    assert 'id="tk-todos"' not in r.text and r.text.count('name="premio_id"') == 2
    # tickets de compra: subir JPG y PDF, rechazar otros, ver, marcar lote, exportar, borrar
    pdf_falso = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"
    r = c.post("/admin/tickets", data={"_csrf": tok, "descripcion": "Carrefour embutidos", "importe": "45,30",
                                       "premio_id": "1", "marcar": "1",
                                       "tickets": [(_foto(), "ticket1.jpg"), (io.BytesIO(pdf_falso), "ticket2.pdf")]},
               content_type="multipart/form-data", follow_redirects=True)
    assert "2 tickets subidos" in r.text and "45,30 €" in r.text
    r = c.post("/admin/tickets", data={"_csrf": tok, "tickets": [(io.BytesIO(b"hola"), "virus.exe")]},
               content_type="multipart/form-data", follow_redirects=True)
    assert "no es JPG, PNG ni PDF" in r.text
    assert len(os.listdir(os.path.join(tmp, "tickets"))) == 2
    r = c.get("/admin/premios")
    assert 'id="tk-todos"' in r.text and '<label class="ya-tiene" hidden>' in r.text
    # un ticket para varios lotes a la vez (y un id inexistente que se ignora)
    c.post("/admin/tickets", data={"_csrf": tok, "descripcion": "Bodega", "premio_id": ["1", "2", "999"], "marcar": "1",
                                   "tickets": [(io.BytesIO(pdf_falso), "bodega.pdf")]}, content_type="multipart/form-data")
    r = c.get("/admin/premios")
    assert "Con ticket: <b>2 de 2</b>" in r.text and " + " in r.text
    c.post("/admin/tickets/3/borrar", data={"_csrf": tok})
    c.post("/admin/premios/2/ticket", data={"_csrf": tok})
    assert c.get("/admin/tickets/1").data[:3] == b"\xff\xd8\xff"
    assert c.get("/admin/tickets/2").data[:4] == b"%PDF"
    assert pub.get("/admin/tickets/1").status_code == 302          # no es público
    assert "Ticket de compra guardado" not in pub.get("/").text    # la marca no se ve en la web pública
    c.post("/admin/premios/2/ticket", data={"_csrf": tok})          # marca manual
    r = c.get("/admin/premios")
    assert "Con ticket: <b>2 de 2</b>" in r.text and "Todos los lotes tienen ya su ticket" in r.text
    c.post("/admin/premios/2/ticket", data={"_csrf": tok})          # y desmarcar
    assert "Con ticket: <b>1 de 2</b>" in c.get("/admin/premios").text
    # un gasto sin lote (papel de regalo) no cambia el valor de los lotes ni las cuentas
    coste_antes = re.search(r"valor total</span><b>([^<]+)", c.get("/admin/premios").text).group(1)
    c.post("/admin/tickets", data={"_csrf": tok, "descripcion": "Papel de regalo", "importe": "6,50",
                                   "tickets": [(_foto(), "papel.jpg")]}, content_type="multipart/form-data")
    r = c.get("/admin/premios")
    assert re.search(r"valor total</span><b>([^<]+)", r.text).group(1) == coste_antes
    assert "Otros gastos sin lote (celo, papel, sobres…): 6,50 €" in r.text
    c.post("/admin/tickets/4/borrar", data={"_csrf": tok})
    r = c.get("/admin/tickets.zip")
    import zipfile as _zf
    zt = _zf.ZipFile(io.BytesIO(r.data))
    nombres = zt.namelist()
    assert "tickets/01-Carrefour-embutidos.jpg" in nombres and "tickets/02-Carrefour-embutidos.pdf" in nombres
    assert "45,30" in zt.read("indice.csv").decode("utf-8-sig") and "Total: 45,30 €" in zt.read("LEEME.txt").decode()

    # copia de seguridad: exportar, cambiar algo, importar y comprobar que vuelve
    r = c.get("/admin/copia.zip")
    assert r.status_code == 200 and r.data[:2] == b"PK"
    import zipfile
    zf = zipfile.ZipFile(io.BytesIO(r.data))
    assert "cestaola.db" in zf.namelist() and any(n.startswith("fotos/") for n in zf.namelist())
    copia = r.data
    c.post("/admin/compra/1/borrar", data={"_csrf": tok})
    assert "OLA-0001" not in c.get("/admin?estado=todas").text
    r = c.post("/admin/importar", data={"_csrf": tok, "copia": (io.BytesIO(copia), "c.zip")},
               content_type="multipart/form-data", follow_redirects=True)
    assert "Marca la casilla" in r.text
    r = c.post("/admin/importar", data={"_csrf": tok, "confirmo": "1", "copia": (io.BytesIO(copia), "c.zip")},
               content_type="multipart/form-data", follow_redirects=True)
    assert "Copia importada" in r.text and "OLA-0001" in c.get("/admin?estado=todas").text
    assert "2 tickets" in r.text and len(os.listdir(os.path.join(tmp, "tickets"))) == 2
    c.post("/admin/tickets/2/borrar", data={"_csrf": tok})
    assert len(os.listdir(os.path.join(tmp, "tickets"))) == 1
    assert len(os.listdir(os.path.join(tmp, "copias"))) == 1
    r = c.post("/admin/importar", data={"_csrf": tok, "confirmo": "1", "copia": (io.BytesIO(b"no es zip"), "x.zip")},
               content_type="multipart/form-data", follow_redirects=True)
    assert "no es un .zip" in r.text
    assert pub.get("/admin/copia.zip").status_code == 302

    # copia por Telegram (manual y nocturna)
    docs = []
    tg.enviar_documento = lambda token, chats, datos, nombre, texto="": (
        docs.append((nombre, datos[:2], texto)) or [(c_, True, "") for c_ in tg.chats_de(chats)])
    r = c.post("/admin/ajustes", data={"_csrf": tok, "accion": "tg_copia", "telegram_chats": "111, -222"},
               follow_redirects=True)
    assert r.text.count("copia enviada") == 2 and docs[-1][1] == b"PK" and "reservas" in docs[-1][2]
    from cestaola import nocturna
    with app.app_context():
        assert nocturna.enviar_copia(tmp)[1] == ["La copia nocturna está desactivada en Ajustes."]
    c.post("/admin/ajustes", data={"_csrf": tok, "accion": "tg_guardar", "telegram_chats": "111, -222",
                                   "telegram_copia": "1"})
    with app.app_context():
        assert nocturna.enviar_copia(tmp)[1] == ["Sin cambios desde la última copia: no se envía."]
    c.post("/admin/compra/2/nota", data={"_csrf": tok, "nota": "cambio"})
    with app.app_context():
        ok, msgs = nocturna.enviar_copia(tmp)
        assert ok and len(msgs) == 2, msgs

    # cuenta atrás y cierre automático
    from datetime import datetime as _dt, timedelta as _td
    base = {"_csrf": tok, "precio": "2,50", "titulo": "Cesta OLA 2026", "prefijo": "ola", "max_por_compra": "40",
            "bizum_nombre": ["Ana", "Pedro"], "bizum_tel": ["600 111 222", "611 222 333"], "mano_nombre": ["Luis", "Marta"]}
    dentro = (_dt.now() + _td(days=2, hours=3)).strftime("%Y-%m-%dT%H:%M")
    r = c.post("/admin/ajustes", data=dict(base, cuenta_atras="sorteo"), follow_redirects=True)
    assert "falta la fecha y hora del sorteo" in r.text and "cuenta-atras" not in pub.get("/").text
    c.post("/admin/ajustes", data=dict(base, cuenta_atras="sorteo", sorteo_dt=dentro))
    r = pub.get("/")
    assert "Faltan para el sorteo" in r.text and '<b data-u="d">2</b>' in r.text
    pasado = (_dt.now() - _td(minutes=1)).strftime("%Y-%m-%dT%H:%M")
    c.post("/admin/ajustes", data=dict(base, cuenta_atras="cierre", cierre_dt=pasado, cierre_auto="1"))
    r = pub.get("/")
    assert "¡La venta de papeletas ha terminado!" in r.text and "Venta cerrada" in r.text and "Quiero mis papeletas" not in r.text
    assert "Cerrada automáticamente" in c.get("/admin").text
    c.post("/admin/ajustes", data=dict(base, cuenta_atras="no", cierre_dt=pasado))      # sin cierre automático
    assert "Venta abierta" in pub.get("/").text and "cuenta-atras" not in pub.get("/").text

    # cierre
    c.post("/admin/ajustes", data={"_csrf": tok, "accion": "estado", "valor": "cerrada"})
    r = pub.post("/participar", data={"_csrf": tok, "token": token, "cantidad": "1", "pago": "mano:0"})
    assert "cerrada" in pub.get("/").text
    assert "csv" in c.get("/admin/exportar.csv").headers["Content-Type"]
    assert pub.get("/admin").status_code == 302
    assert pub.get("/admin/papeletas.pdf").status_code == 302
    # empezar de cero: frase obligatoria, copia previa, aviso y venta abierta
    tok = _csrf(c.get("/admin/ajustes").text)
    assert 'id="reinicio"' in c.get("/admin/ajustes").text
    enviados.clear()
    n_lotes_foto = len(os.listdir(os.path.join(tmp, "fotos")))
    r = c.post("/admin/reiniciar", data={"_csrf": tok, "confirmacion": "empezar", "fechas": "1", "lotes": "1",
                                          "tickets": "1"}, follow_redirects=True)
    assert "No se ha borrado nada" in r.text and "OLA-0001" in c.get("/admin?estado=todas").text
    c.post("/admin/ajustes", data={"_csrf": tok, "precio": "2,50", "titulo": "Cesta OLA 2026", "prefijo": "ola",
                                   "max_por_compra": "40", "bizum_nombre": ["Ana"], "bizum_tel": ["600 111 222"],
                                   "mano_nombre": ["Luis"], "fecha_sorteo": "23 dic", "cuenta_atras": "cierre",
                                   "cierre_dt": "2020-01-01T10:00", "cierre_auto": "1"})
    assert "Venta cerrada" in pub.get("/").text                     # cierre automático vencido
    r = c.post("/admin/reiniciar", data={"_csrf": tok, "confirmacion": "  empezar   de cero ", "fechas": "1",
                                          "lotes": "1", "tickets": "1"}, follow_redirects=True)
    assert "Todo a cero" in r.text and "participantes" in r.text and "lotes" in r.text
    previas = [f for f in os.listdir(os.path.join(tmp, "copias")) if f.startswith("antes-de-empezar-de-cero-")]
    assert len(previas) == 1
    assert any("Se ha empezado de cero" in e[2] for e in enviados)
    assert os.listdir(os.path.join(tmp, "fotos")) == [] and os.listdir(os.path.join(tmp, "tickets")) == []
    assert n_lotes_foto > 0
    r = pub.get("/")
    assert "Venta abierta" in r.text and "Cesta OLA 2026" in r.text and "2,50 €" in r.text and "cuenta-atras" not in r.text
    assert "Hola, <b>" not in r.text and pub.get(f"/mi/{token}").status_code == 404
    assert "Nada por aquí" in c.get("/admin?estado=todas").text
    # alguien nuevo se apunta y la numeración vuelve a empezar
    t3 = _csrf(pub.get("/").text)
    r = pub.post("/participar", data={"_csrf": t3, "nombre": "Nueva Persona", "telefono": "600999888",
                                      "cantidad": "1", "pago": "mano:0"}, follow_redirects=True)
    assert "OLA-0001" in r.text

    # Docker: hora de la copia nocturna y versión sin .git
    from datetime import datetime as _d
    from cestaola import programador
    assert programador.hora_programada("03:00") == (3, 0) and programador.hora_programada("25:99") == (3, 0)
    assert programador.siguiente(_d(2026, 12, 8, 2, 0), 3, 0) == _d(2026, 12, 8, 3, 0)
    assert programador.siguiente(_d(2026, 12, 8, 3, 0), 3, 0) == _d(2026, 12, 9, 3, 0)

    print("OK", tmp)
    return tmp


def test_fondos_y_entregas():
    """Encargado de fondos, dinero pendiente de entregar, aviso por WhatsApp y entregas apuntadas."""
    from urllib.parse import unquote
    tmp = tempfile.mkdtemp()
    app = create_app({"DATA_DIR": tmp, "ADMIN_PASSWORD": "secreta", "SECRET_KEY": "x",
                      "SESSION_COOKIE_SECURE": False, "TESTING": True})
    from cestaola import telegram as tg
    enviados = []
    tg.enviar_en_segundo_plano = lambda token, chats, texto: enviados.append(texto)
    c = app.test_client()
    tok = _csrf(c.get("/").text)
    c.post("/admin/login", data={"_csrf": tok, "clave": "secreta"})
    tok = _csrf(c.get("/admin/ajustes").text)
    c.post("/admin/ajustes", data={"_csrf": tok, "precio": "5", "titulo": "Sorteo OLA", "prefijo": "OLA",
                                   "max_por_compra": "50", "bizum_nombre": ["Ana", ""], "bizum_tel": ["600111222", ""],
                                   "mano_nombre": ["Luis", "Ana", ""], "mano_tel": ["611 222 333", "", ""],
                                   "fondos": "Ana"})
    r = c.get("/admin/ajustes").text
    assert 'value="611 222 333"' in r and '<option value="Ana" selected>' in r
    # Luis cobra 9 papeletas en mano (45 €), Ana 2 por Bizum (10 €)
    for pago, n in (("mano:0", 9), ("bizum:0", 2)):
        c.post("/admin/compra/nueva", data={"_csrf": tok, "nombre": f"P {pago}", "cantidad": str(n),
                                            "pago": pago, "confirmada": "1"})
    r = c.get("/admin").text
    assert "Encargado de fondos: <b>Ana</b> · 600111222" in r
    assert "45,00 €" in r and "cobrado, aún sin entregar a Ana" in r
    aviso = unquote(re.search(r'href="(https://wa.me/34611222333[^"]+)"', r).group(1))
    assert "45,00 € en mano (9 papeletas)" in aviso
    assert "pendientes de entregar a Ana (600111222), que es quien guarda los fondos" in aviso
    assert "cuándo" not in aviso.lower()
    assert "Te pagaron:\n• P mano:0: 9 papeletas · 45,00 €" in aviso
    assert "wa.me/34600111222" not in r            # al encargado no se le avisa
    # no deja apuntar más de lo pendiente
    r = c.post("/admin/entregas", data={"_csrf": tok, "metodo": "mano", "receptor": "Luis", "importe": "50"},
               follow_redirects=True).text
    assert "solo tiene 45,00 €" in r
    r = c.post("/admin/entregas", data={"_csrf": tok, "metodo": "mano", "receptor": "Luis", "importe": "20"},
               follow_redirects=True).text
    assert "Luis ha entregado 20,00 € a Ana. Le quedan 25,00 €" in r
    assert any("Luis ha entregado 20,00 €" in e for e in enviados)
    aviso = unquote(re.search(r'href="(https://wa.me/34611222333[^"]+)"', r).group(1))
    assert "Ya has entregado 20,00 €" in aviso and "Quedan 25,00 €" in aviso
    assert c.post("/admin/entregas", data={"_csrf": tok, "metodo": "bizum", "receptor": "Ana",
                                           "importe": "5"}).status_code == 404
    # deshacer
    c.post("/admin/entregas/1/borrar", data={"_csrf": tok})
    assert "Entregas apuntadas" not in c.get("/admin").text
    c.post("/admin/entregas", data={"_csrf": tok, "metodo": "mano", "receptor": "Luis", "importe": "45"})
    r = c.get("/admin").text
    assert "cobrado, aún sin entregar" not in r and "wa.me/34611222333" not in r
    # sin encargado: «pendiente de ingresar»
    c.post("/admin/entregas/2/borrar", data={"_csrf": tok})
    c.post("/admin/ajustes", data={"_csrf": tok, "precio": "5", "titulo": "Sorteo OLA", "prefijo": "OLA",
                                   "max_por_compra": "50", "bizum_nombre": ["Ana"], "bizum_tel": ["600111222"],
                                   "mano_nombre": ["Luis"], "mano_tel": ["611 222 333"], "fondos": ""})
    r = c.get("/admin").text
    assert "Sin encargado de fondos" in r
    assert "pendientes de ingresar" in unquote(re.search(r'href="(https://wa.me/34611222333[^"]+)"', r).group(1))
    assert "wa.me/34600111222" in r                # sin encargado, a Ana también se le puede avisar
    # empezar de cero borra las entregas
    c.post("/admin/entregas", data={"_csrf": tok, "metodo": "mano", "receptor": "Luis", "importe": "5"})
    c.post("/admin/reiniciar", data={"_csrf": tok, "confirmacion": "empezar de cero"})
    assert "Entregas apuntadas" not in c.get("/admin").text


def test_fondos_nombres_antiguos():
    """Un organizador que cobró por Bizum y en mano sale una sola vez; un nombre antiguo se puede unir."""
    from urllib.parse import unquote
    tmp = tempfile.mkdtemp()
    app = create_app({"DATA_DIR": tmp, "ADMIN_PASSWORD": "secreta", "SECRET_KEY": "x",
                      "SESSION_COOKIE_SECURE": False, "TESTING": True})
    from cestaola import telegram as tg
    tg.enviar_en_segundo_plano = lambda *a: None
    c = app.test_client()
    tok = _csrf(c.get("/").text)
    c.post("/admin/login", data={"_csrf": tok, "clave": "secreta"})
    tok = _csrf(c.get("/admin").text)
    base = {"_csrf": tok, "precio": "2", "titulo": "Sorteo", "prefijo": "OLA", "max_por_compra": "50"}
    # Al principio: «Lobo Larrazabal» por Bizum y Lobo y Conchi en mano
    c.post("/admin/ajustes", data={**base, "bizum_nombre": ["Lobo Larrazabal"], "bizum_tel": ["610282987"],
                                   "mano_nombre": ["Lobo", "Conchi"], "mano_tel": ["", "636040681"]})
    for pago, n in (("bizum:0", 49), ("mano:0", 3), ("mano:1", 40)):
        c.post("/admin/compra/nueva", data={"_csrf": tok, "nombre": f"P {pago}", "cantidad": str(n),
                                            "pago": pago, "confirmada": "1"})
    # Luego: Bizum a «Lobo», Lobo deja de recoger en mano y pasa a encargado de fondos
    c.post("/admin/ajustes", data={**base, "bizum_nombre": ["Lobo"], "bizum_tel": ["610282987"],
                                   "mano_nombre": ["Conchi"], "mano_tel": ["636040681"], "fondos": "Lobo"})
    c.post("/admin/compra/nueva", data={"_csrf": tok, "nombre": "P nueva", "cantidad": "31",
                                        "pago": "bizum:0", "confirmada": "1"})
    c.post("/admin/entregas", data={"_csrf": tok, "receptor": "Lobo Larrazabal", "importe": "98"})
    r = c.get("/admin").text
    assert r.count("· <b>Lobo</b>") == 1 and "📱 Bizum + 💶 Mano · <b>Lobo</b>" in r
    assert "No está en Ajustes" in r and 'name="viejo" value="Lobo Larrazabal"' in r
    r = c.post("/admin/receptores/unir", data={"_csrf": tok, "viejo": "Lobo Larrazabal", "nuevo": "Lobo"},
               follow_redirects=True).text
    assert "Unido: 1 reserva de «Lobo Larrazabal» ahora son de Lobo" in r
    assert "<b>Lobo Larrazabal</b>" not in r and "Entregas apuntadas" not in r
    assert r.count("· <b>Lobo</b>") == 1 and "166,00 €" in r     # 98 + 6 + 62
    # Conchi sigue con lo suyo y el aviso lleva a Lobo con su móvil
    aviso = unquote(re.search(r'href="(https://wa.me/34636040681[^"]+)"', r).group(1))
    assert "80,00 € en mano" in aviso and "entregar a Lobo (610282987)" in aviso
    assert "quien=%2A%7CLobo" in r or "quien=*%7CLobo" in r
    assert c.get("/admin?estado=todas&quien=*|Lobo").text.count("OLA-00") >= 3


def test_sorteo_autoguardado():
    """Elegir un premiado se guarda al momento, sin pulsar «Guardar premiados»."""
    tmp = tempfile.mkdtemp()
    app = create_app({"DATA_DIR": tmp, "ADMIN_PASSWORD": "secreta", "SECRET_KEY": "x",
                      "SESSION_COOKIE_SECURE": False, "TESTING": True})
    from cestaola import telegram as tg
    tg.enviar_en_segundo_plano = lambda *a: None
    c = app.test_client()
    tok = _csrf(c.get("/").text)
    c.post("/admin/login", data={"_csrf": tok, "clave": "secreta"})
    tok = _csrf(c.get("/admin").text)
    c.post("/admin/premios/nuevo", data={"_csrf": tok, "nombre": "Cesta", "precio": "85"})
    c.post("/admin/compra/nueva", data={"_csrf": tok, "nombre": "María", "telefono": "600123123", "cantidad": "3", "pago": "mano:", "confirmada": "1"})
    r = c.get("/admin/sorteo").text
    assert 'data-autoguardar="/admin/sorteo/premio/1"' in r
    assert '<option value="entregado" selected>✅ Entregado</option>' in r      # por defecto, entregado
    assert c.post("/admin/sorteo/premio/1", data={"ganador_1": "1"}).status_code == 400      # sin CSRF
    r = c.post("/admin/sorteo/premio/1", data={"_csrf": tok, "ganador_1": "1", "entrega_1": "pendiente",
                                               "guardado_1": "Despacho"})
    assert r.get_json() == {"ok": True}
    r = c.get("/admin/sorteo").text
    assert '<option value="1" selected>María</option>' in r and "🏆 María" in r
    assert "💬 Avisar" in r and "Ya recogido" not in r            # pendiente: botón verde
    r = c.post("/admin/sorteo/premio/1", data={"_csrf": tok, "ganador_1": "1", "entrega_1": "otro",
                                               "recogido_1": "  Juan  Pérez ", "guardado_1": "Despacho"})
    r = c.get("/admin/sorteo").text
    assert "lo recogió Juan Pérez" in r and "💬 Ya recogido" in r and 'value="Juan Pérez"' in r
    from urllib.parse import unquote
    assert "ya lo recogió Juan Pérez ✅" in unquote(r)
    c.post("/admin/sorteo/premio/1", data={"_csrf": tok, "ganador_1": "1", "entrega_1": "entregado", "recogido_1": "Juan"})
    assert "lo recogió" not in c.get("/admin/sorteo").text
    c.post("/admin/sorteo/premio/1", data={"_csrf": tok, "ganador_1": ""})
    assert "🏆 María" not in c.get("/admin/sorteo").text
    assert c.post("/admin/sorteo/premio/99", data={"_csrf": tok}).status_code == 404


if __name__ == "__main__":
    test_flujo_completo()
    test_fondos_y_entregas()
    test_fondos_nombres_antiguos()
    test_sorteo_autoguardado()
