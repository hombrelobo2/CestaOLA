# SPDX-License-Identifier: GPL-3.0-or-later
# CestaOLA · Code por Hombrelobo
"""CestaOLA: web para el sorteo de la cesta de la empresa."""
import csv
import hmac
import html
import io
import json
import os
import re
import secrets
import shutil
import unicodedata
import uuid
from urllib.parse import quote
from datetime import datetime
from functools import wraps

from flask import (Flask, Response, abort, flash, g, make_response, redirect,
                   render_template, request, send_from_directory, session, url_for)

from . import db as D
from . import pdfs
from . import telegram
from . import copias
from . import tickets as T

COOKIE = "cestaola_persona"
RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def version():
    """('1.0.0', '04241ac'). Lee VERSION y el commit desde .git sin ejecutar git
    (el servicio corre con otro usuario y git se negaría por 'dubious ownership')."""
    try:
        num = open(os.path.join(RAIZ, "VERSION")).read().strip()
    except OSError:
        num = "?"
    commit = ""
    try:
        git = os.path.join(RAIZ, ".git")
        head = open(os.path.join(git, "HEAD")).read().strip()
        if head.startswith("ref: "):
            ref = head[5:]
            ruta = os.path.join(git, ref)
            if os.path.exists(ruta):
                commit = open(ruta).read().strip()
            else:
                for linea in open(os.path.join(git, "packed-refs")):
                    if linea.strip().endswith(" " + ref):
                        commit = linea.split()[0]
        else:
            commit = head
    except OSError:
        commit = os.environ.get("CESTAOLA_COMMIT", "")   # en Docker no hay .git: lo pasa la imagen
    return num, commit[:7]
FOTO_EXT = {"jpg", "jpeg", "png", "webp", "heic", "heif", "gif"}


def euros(cent):
    """1234 -> '12,34 €' (formato español)."""
    cent = int(cent or 0)
    signo = "-" if cent < 0 else ""
    cent = abs(cent)
    e, c = divmod(cent, 100)
    miles = f"{e:,}".replace(",", ".")
    return f"{signo}{miles},{c:02d} €"


def telefono_wa(tel):
    """'600 11 22 33' / '+34 600...' / '0034...' -> '34600112233' (formato de wa.me). '' si no vale."""
    d = re.sub(r"\D", "", tel or "")
    if d.startswith("00"):
        d = d[2:]
    if len(d) == 9 and d[0] in "6789":      # número español sin prefijo
        d = "34" + d
    return d if 10 <= len(d) <= 15 else ""


def limpiar_telefono(tel):
    return " ".join((tel or "").split())[:20]


def a_cent(texto):
    """'12,5' / '12.50' / '12' -> 1250. Devuelve None si no es válido."""
    t = (texto or "").strip().replace("€", "").replace(" ", "")
    if not t:
        return 0
    if "," in t:
        t = t.replace(".", "").replace(",", ".")
    try:
        v = round(float(t) * 100)
    except ValueError:
        return None
    return v if v >= 0 else None


def create_app(test_config=None):
    app = Flask(__name__)
    app.config.update(
        DATA_DIR=os.environ.get("CESTAOLA_DATA", os.path.join(os.getcwd(), "data")),
        SECRET_KEY=os.environ.get("CESTAOLA_SECRET_KEY") or secrets.token_hex(32),
        ADMIN_PASSWORD=os.environ.get("CESTAOLA_ADMIN_PASSWORD", ""),
        BASE_URL=os.environ.get("CESTAOLA_BASE_URL", "").rstrip("/"),
        MAX_CONTENT_LENGTH=25 * 1024 * 1024,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("CESTAOLA_COOKIE_SECURE", "1") == "1",
    )
    if test_config:
        app.config.update(test_config)

    # Detrás de un proxy inverso (Nginx Proxy Manager, Cloudflare Tunnel, Caddy...)
    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    D.init_db(app)
    app.teardown_appcontext(D.close_db)
    app.jinja_env.filters["euros"] = euros
    app.config["VERSION"], app.config["COMMIT"] = version()
    app.jinja_env.globals["version"] = app.config["VERSION"]
    app.jinja_env.globals["commit"] = app.config["COMMIT"]

    # ---------------------------------------------------------------- utilidades
    def csrf_token():
        if "_csrf" not in session:
            session["_csrf"] = secrets.token_urlsafe(24)
        return session["_csrf"]

    app.jinja_env.globals["csrf_token"] = csrf_token

    @app.before_request
    def comprobar_csrf():
        if request.method == "POST":
            enviado = request.form.get("_csrf", "")
            if not enviado or not hmac.compare_digest(enviado, session.get("_csrf", "")):
                abort(400, "La sesión ha caducado. Vuelve atrás, recarga la página e inténtalo de nuevo.")

    @app.context_processor
    def comunes():
        if "aj" not in g:
            g.aj = D.ajustes()
        return {"aj": g.aj, "es_admin": session.get("admin", False)}

    def url_externa(endpoint, **kw):
        if app.config["BASE_URL"]:
            return app.config["BASE_URL"] + url_for(endpoint, **kw)
        return url_for(endpoint, _external=True, **kw)

    def concepto(compra_id):
        if "aj" not in g:
            g.aj = D.ajustes()
        return f"{g.aj['prefijo']}-{compra_id:04d}"

    app.jinja_env.globals["concepto"] = concepto

    def whatsapp(nombre, telefono, token, compra=None, en_bolsa=None):
        """Enlace wa.me que abre el chat de esa persona con el mensaje y el enlace al resguardo ya escritos."""
        num = telefono_wa(telefono)
        if not num:
            return ""
        aj = g.aj if "aj" in g else D.ajustes()
        nombre_pila = (nombre or "").split()[0] if nombre else ""
        if compra is not None:
            estado = {"confirmado": "pagado ✅", "pendiente": "pendiente de pago", "rechazado": "anulado"}[compra["estado"]]
            n = compra["cantidad"]
            linea = (f"Tu resguardo del {aj['titulo']}: {concepto(compra['id'])}, {n} papeleta{'s' if n != 1 else ''}, "
                     f"{euros(n * compra['precio_cent'])} ({estado}).")
            pdf = url_externa("resguardo", token=token, cid=compra["id"])
        else:
            linea = f"Tu resguardo del {aj['titulo']}" + (f" ({en_bolsa} papeleta{'s' if en_bolsa != 1 else ''} en la bolsa)." if en_bolsa is not None else ".")
            pdf = url_externa("resguardo_total", token=token)
        texto = f"Hola {nombre_pila} 👋\n{linea}\n📄 {pdf}\n🎟️ Tus papeletas: {url_externa('mi', token=token)}"
        return f"https://wa.me/{num}?text={quote(texto)}"

    app.jinja_env.globals["whatsapp"] = whatsapp

    def whatsapp_premio(persona, lotes):
        """wa.me con la enhorabuena y los lotes que le han tocado. lotes = [(número, premio), ...]"""
        num = telefono_wa(persona["telefono"])
        if not num:
            return ""
        aj = g.aj if "aj" in g else D.ajustes()
        pila = persona["nombre"].split()[0] if persona["nombre"] else ""
        uno = len(lotes) == 1
        lineas = [f"¡Enhorabuena, {pila}! 🎉🏆",
                  f"En el {aj['titulo']} te ha{'' if uno else 'n'} tocado:"]
        for n, p in lotes:
            linea = f"🎁 Lote {n}: {p['nombre']}"
            if p["entregado"]:
                linea += f" (ya lo recogió {p['recogido_por']} ✅)" if p["recogido_por"] else " (ya entregado ✅)"
            elif p["guardado"]:
                linea += f"\n    📦 Está guardado en: {p['guardado']}"
            lineas.append(linea)
        pendientes = [p for _, p in lotes if not p["entregado"]]
        if not pendientes:
            cierre = "¡Que lo disfrutes!" if uno else "¡Que los disfrutes!"
        elif all(p["guardado"] for p in pendientes):
            cierre = "Pásate a recogerlo cuando puedas." if len(pendientes) == 1 else "Pásate a recogerlos cuando puedas."
        else:
            cierre = "Habla con la organización para recogerlo." if len(pendientes) == 1 else "Habla con la organización para recogerlos."
        lineas += ["", cierre, f"🎟️ {url_externa('mi', token=persona['token'])}"]
        return f"https://wa.me/{num}?text={quote(chr(10).join(lineas))}"

    def whatsapp_fondos(r):
        """wa.me al organizador r (fila de D.por_receptor) con lo que tiene pendiente de entregar."""
        num = telefono_wa(r["tel"])
        if not num or r["encargado"] or r["por_entregar"] <= 0:
            return ""
        aj = g.aj if "aj" in g else D.ajustes()
        pila = r["receptor"].split()[0]
        como = ("entre Bizum y en mano" if len(r["metodos"]) > 1
                else "por Bizum" if r["metodo"] == "bizum" else "en mano")
        n = r["papeletas"]
        lineas = [f"Hola {pila} 👋",
                  f"Del {aj['titulo']} llevas cobrados {euros(r['confirmado'])} {como} "
                  f"({n} papeleta{'s' if n != 1 else ''})."]
        detalle = D.get_db().execute(
            "SELECT pe.nombre, SUM(c.cantidad) AS n, SUM(c.cantidad*c.precio_cent) AS cent FROM compras c "
            "JOIN personas pe ON pe.id = c.persona_id WHERE c.receptor=? AND c.estado='confirmado' "
            "GROUP BY pe.id ORDER BY pe.nombre COLLATE NOCASE", (r["receptor"],)).fetchall()
        if detalle:
            lineas += ["", "Te pagaron:"]
            lineas += [f"• {d['nombre']}: {d['n']} papeleta{'s' if d['n'] != 1 else ''} · {euros(d['cent'])}" for d in detalle]
            lineas.append("")
        if r["entregado"]:
            lineas.append(f"Ya has entregado {euros(r['entregado'])}, ¡gracias!")
        f = aj["fondos"]
        if f:
            quien = f["nombre"] + (f" ({f['tel']})" if f["tel"] else "")
            lineas.append(f"Quedan {euros(r['por_entregar'])} pendientes de entregar a {quien}, que es quien guarda los fondos.")
        else:
            lineas.append(f"Quedan {euros(r['por_entregar'])} pendientes de ingresar.")
        lineas += ["", "¡Gracias por echar una mano con el sorteo! 🙌"]
        return f"https://wa.me/{num}?text={quote(chr(10).join(lineas))}"

    app.jinja_env.globals["whatsapp_fondos"] = whatsapp_fondos

    def nombre_resguardo(nombre, sufijo):
        """Siempre igual: resguardo-Nombre-Apellido-CESTA-0017 (o ...-resumen si junta varias reservas)."""
        base = "-".join(re.sub(r"[^\w]+", " ", nombre).split())[:50] or "participante"
        return f"resguardo-{base}-{sufijo}"
    app.jinja_env.globals["ahora"] = lambda: datetime.now().strftime("%H%M%S")

    def solo_admin(f):
        @wraps(f)
        def w(*a, **kw):
            if not session.get("admin"):
                return redirect(url_for("admin_login", siguiente=request.path))
            return f(*a, **kw)
        return w

    def guardar_foto(fichero):
        """Guarda la foto reducida a 1600 px en JPEG. Devuelve el nombre o None."""
        if not fichero or not fichero.filename:
            return None
        ext = fichero.filename.rsplit(".", 1)[-1].lower() if "." in fichero.filename else ""
        if ext not in FOTO_EXT:
            flash("Formato de foto no admitido (usa JPG, PNG o WEBP).", "error")
            return None
        from PIL import Image, ImageOps
        try:
            img = Image.open(fichero.stream)
            img = ImageOps.exif_transpose(img)
            img.thumbnail((1600, 1600))
            if img.mode not in ("RGB", "L"):
                fondo = Image.new("RGB", img.size, (255, 255, 255))
                fondo.paste(img, mask=img.convert("RGBA").split()[-1])
                img = fondo
            nombre = f"{uuid.uuid4().hex}.jpg"
            img.convert("RGB").save(os.path.join(app.config["DATA_DIR"], "fotos", nombre),
                                    "JPEG", quality=85, optimize=True)
            return nombre
        except Exception:
            flash("No se pudo leer la foto. Prueba con otra en JPG o PNG.", "error")
            return None

    def borrar_foto(nombre):
        if nombre:
            ruta = os.path.join(app.config["DATA_DIR"], "fotos", os.path.basename(nombre))
            if os.path.exists(ruta):
                os.remove(ruta)

    # ---------------------------------------------------------------- público
    @app.get("/")
    def inicio():
        persona = D.persona_por_token(request.cookies.get(COOKIE))
        mis = None
        if persona:
            mis = D.get_db().execute(
                "SELECT COALESCE(SUM(CASE WHEN estado='confirmado' THEN cantidad END),0) c, "
                "COALESCE(SUM(CASE WHEN estado='pendiente' THEN cantidad END),0) p "
                "FROM compras WHERE persona_id=?", (persona["id"],)).fetchone()
        return render_template("inicio.html", premios=D.premios(), res=D.resumen(),
                               persona=persona, mis=mis)

    @app.post("/participar")
    def participar():
        aj = D.ajustes()
        if not aj["abierta"]:
            flash("La venta de papeletas está cerrada.", "error")
            return redirect(url_for("inicio"))
        if request.form.get("web"):          # trampa para bots
            return redirect(url_for("inicio"))
        token = request.form.get("token", "")
        persona = D.persona_por_token(token) if token else None
        nombre = " ".join((request.form.get("nombre") or "").split())[:60]
        pago = D.opcion_pago(aj, request.form.get("pago", ""))
        try:
            cantidad = int(request.form.get("cantidad", "0"))
        except ValueError:
            cantidad = 0
        destino = url_for("mi", token=persona["token"]) if persona else url_for("inicio")
        telefono = limpiar_telefono(request.form.get("telefono"))
        if not persona and len(nombre) < 2:
            flash("Escribe tu nombre (y apellido, para no confundirte con otro compañero).", "error")
            return redirect(destino + "#participar")
        if not persona and not telefono_wa(telefono):
            flash("Escribe tu teléfono móvil (para mandarte el resguardo por WhatsApp).", "error")
            return redirect(destino + "#participar")
        if cantidad < 1 or cantidad > aj["max_por_compra"]:
            flash(f"Elige entre 1 y {aj['max_por_compra']} papeletas.", "error")
            return redirect(destino + "#participar")
        if not pago:
            flash("Elige cómo y a quién vas a pagar.", "error")
            return redirect(destino + "#participar")
        db = D.get_db()
        if not persona:
            token = D.nuevo_token()
            cur = db.execute("INSERT INTO personas (nombre, token, telefono) VALUES (?, ?, ?)", (nombre, token, telefono))
            persona_id = cur.lastrowid
        else:
            persona_id, token = persona["id"], persona["token"]
        cur = db.execute(
            "INSERT INTO compras (persona_id, cantidad, precio_cent, metodo, receptor, receptor_tel) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (persona_id, cantidad, aj["precio_cent"], pago["metodo"], pago["nombre"], pago["tel"]))
        db.commit()
        importe = euros(cantidad * aj["precio_cent"])
        telegram.enviar_en_segundo_plano(
            aj["telegram_token"], aj["telegram_chats"],
            telegram.mensaje_reserva(aj, (persona["nombre"] if persona else nombre)
                                     + (f" · {persona['telefono'] if persona else telefono}" if (persona["telefono"] if persona else telefono) else ""),
                                     cantidad, importe,
                                     concepto(cur.lastrowid), pago,
                                     url_externa("admin", estado="pendiente", quien=f"{pago['metodo']}|{pago['nombre']}"),
                                     nueva_persona=not persona))
        resp = make_response(redirect(url_for("mi", token=token, nueva=cur.lastrowid)))
        recordar_persona(resp, token, sustituir=True)
        return resp

    def recordar_persona(resp, token, sustituir):
        """El móvil recuerda a quién pertenece para saludarle y sumar papeletas a su nombre.
        - Nunca en el móvil de un organizador con sesión abierta: abre enlaces de otros a diario.
        - Al abrir un enlace personal no se pisa a quien ya estaba recordado (enlaces reenviados).
        - Al reservar (sustituir=True) sí: quien reserva en ese móvil es esa persona."""
        if session.get("admin"):
            return
        if not sustituir and D.persona_por_token(request.cookies.get(COOKIE)):
            return
        resp.set_cookie(COOKIE, token, max_age=3600 * 24 * 400, httponly=True, samesite="Lax",
                        secure=app.config["SESSION_COOKIE_SECURE"])

    @app.get("/mi/<token>")
    def mi(token):
        persona = D.persona_por_token(token)
        if not persona:
            abort(404, "Este enlace no corresponde a ninguna participación.")
        compras = D.get_db().execute(
            "SELECT * FROM compras WHERE persona_id=? ORDER BY id DESC", (persona["id"],)).fetchall()
        confirmadas = sum(c["cantidad"] for c in compras if c["estado"] == "confirmado")
        pendientes = sum(c["cantidad"] for c in compras if c["estado"] == "pendiente")
        premiado = [p for p in D.premios() if p["ganador_id"] == persona["id"]]
        nueva = request.args.get("nueva", type=int)
        resp = make_response(render_template(
            "mi.html", persona=persona, compras=compras, confirmadas=confirmadas,
            pendientes=pendientes, enlace=url_externa("mi", token=token), nueva=nueva,
            premiado=premiado))
        recordar_persona(resp, token, sustituir=False)
        return resp

    @app.get("/mi/<token>/resguardo")
    def resguardo_total(token):
        """Resguardo con todas las reservas (no anuladas) de una persona."""
        persona = D.persona_por_token(token)
        if not persona:
            abort(404)
        compras = D.get_db().execute(
            "SELECT * FROM compras WHERE persona_id=? AND estado!='rechazado' ORDER BY id", (persona["id"],)).fetchall()
        if not compras:
            abort(404, "Esta persona no tiene reservas.")
        if len(compras) == 1:
            return resguardo(token, compras[0]["id"])
        conf = sum(c["cantidad"] for c in compras if c["estado"] == "confirmado")
        formas = {("Bizum" if c["metodo"] == "bizum" else "En mano") + (f" a {c['receptor']}" if c["receptor"] else "")
                  for c in compras}
        resumen = {
            "cantidad": sum(c["cantidad"] for c in compras),
            "importe_cent": sum(c["cantidad"] * c["precio_cent"] for c in compras),
            "pago_txt": formas.pop() if len(formas) == 1 else "Varias formas de pago",
            "reservas": " · ".join(concepto(c["id"]) for c in compras),
            "estado": "confirmado" if all(c["estado"] == "confirmado" for c in compras) else "pendiente",
            "creado": compras[-1]["creado"],
        }
        datos = pdfs.pdf_resguardo(D.ajustes(), persona, resumen, "RESUMEN",
                                   url_externa("mi", token=token), conf)
        return enviar_pdf(datos, nombre_resguardo(persona["nombre"], "resumen"), con_hora=False)

    @app.get("/mi/<token>/resguardo/<int:cid>")
    def resguardo(token, cid):
        persona = D.persona_por_token(token)
        if not persona:
            abort(404)
        db = D.get_db()
        compra = db.execute("SELECT * FROM compras WHERE id=? AND persona_id=?", (cid, persona["id"])).fetchone()
        if not compra:
            abort(404)
        total = db.execute("SELECT COALESCE(SUM(cantidad),0) FROM compras WHERE persona_id=? AND estado='confirmado'",
                           (persona["id"],)).fetchone()[0]
        datos = pdfs.pdf_resguardo(D.ajustes(), persona, compra, concepto(cid),
                                   url_externa("mi", token=token), total)
        return enviar_pdf(datos, nombre_resguardo(persona["nombre"], concepto(cid)), con_hora=False)

    @app.post("/mi/<token>/cambiar-pago/<int:cid>")
    def cambiar_pago(token, cid):
        persona = D.persona_por_token(token)
        if not persona:
            abort(404)
        pago = D.opcion_pago(D.ajustes(), request.form.get("pago", ""))
        if pago:
            D.get_db().execute(
                "UPDATE compras SET metodo=?, receptor=?, receptor_tel=? "
                "WHERE id=? AND persona_id=? AND estado='pendiente'",
                (pago["metodo"], pago["nombre"], pago["tel"], cid, persona["id"]))
            D.get_db().commit()
            flash("Forma de pago cambiada.", "ok")
        return redirect(url_for("mi", token=token))

    @app.get("/olvidar")
    def olvidar():
        resp = make_response(redirect(url_for("inicio")))
        resp.delete_cookie(COOKIE)
        return resp

    @app.get("/fotos/<path:nombre>")
    def foto(nombre):
        return send_from_directory(os.path.join(app.config["DATA_DIR"], "fotos"),
                                   os.path.basename(nombre), max_age=86400 * 30)


    # ---------------------------------------------------------------- admin
    @app.route("/admin/login", methods=["GET", "POST"])
    def admin_login():
        if request.method == "POST":
            clave = app.config["ADMIN_PASSWORD"]
            dada = request.form.get("clave", "")
            if clave and hmac.compare_digest(dada.encode(), clave.encode()):
                session.clear()
                session["admin"] = True
                session.permanent = True
                sig = request.args.get("siguiente", "")
                return redirect(sig if sig.startswith("/admin") else url_for("admin"))
            flash("Contraseña incorrecta." if clave else
                  "No hay contraseña de administración configurada (CESTAOLA_ADMIN_PASSWORD).", "error")
        return render_template("admin/login.html")

    @app.get("/admin/salir")
    def admin_salir():
        session.clear()
        resp = make_response(redirect(url_for("inicio")))
        resp.delete_cookie(COOKIE)          # olvida también a quién «era» este móvil
        return resp

    @app.get("/admin")
    @solo_admin
    def admin():
        filtro = request.args.get("estado", "pendiente")
        quien = request.args.get("quien")   # "bizum|Ana" o "mano|Luis"
        sql = ("SELECT c.*, pe.nombre, pe.token, pe.telefono FROM compras c JOIN personas pe ON pe.id=c.persona_id WHERE 1=1 ")
        args = []
        if filtro in ("pendiente", "confirmado", "rechazado"):
            sql += "AND c.estado=? "
            args.append(filtro)
        if quien and "|" in quien:
            m, r = quien.split("|", 1)
            if m in ("bizum", "mano"):
                sql += "AND c.metodo=? "
                args.append(m)
            sql += "AND c.receptor=? "
            args.append(r)
        sql += "ORDER BY c.id DESC"
        compras = D.get_db().execute(sql, args).fetchall()
        personas = D.personas_con_totales()
        # Avisos de nombres repetidos (posibles duplicados)
        vistos, repetidos = {}, set()
        for p in personas:
            k = p["nombre"].casefold()
            if k in vistos:
                repetidos.add(k)
            vistos[k] = True
        ultima = None
        if session.get("ultima_alta"):
            ultima = D.get_db().execute(
                "SELECT c.*, pe.nombre, pe.token, pe.telefono FROM compras c JOIN personas pe ON pe.id=c.persona_id WHERE c.id=?",
                (session.pop("ultima_alta"),)).fetchone()
        receptores = D.por_receptor()
        return render_template("admin/panel.html", compras=compras, filtro=filtro, quien=quien, ultima=ultima,
                               url_mi=lambda t: url_externa("mi", token=t),
                               res=D.resumen(), personas=personas, repetidos=repetidos,
                               receptores=receptores, entregas=D.entregas(),
                               por_entregar=sum(r["por_entregar"] for r in receptores))

    @app.post("/admin/entregas")
    @solo_admin
    def admin_entrega_nueva():
        """Apunta que un organizador ha entregado (o ingresado) parte del dinero que tenía."""
        receptor = request.form.get("receptor", "")
        fila = next((r for r in D.por_receptor() if r["receptor"] == receptor), None)
        importe = a_cent(request.form.get("importe"))
        if not fila or fila["encargado"]:
            abort(404)
        if not importe:
            flash("Escribe cuánto ha entregado.", "error")
        elif importe > fila["por_entregar"]:
            flash(f"{receptor or 'Ese organizador'} solo tiene {euros(fila['por_entregar'])} pendientes de entregar. "
                  "No se ha apuntado nada.", "error")
        else:
            D.get_db().execute("INSERT INTO entregas (metodo, receptor, importe_cent) VALUES (?, ?, ?)",
                               (fila["metodo"], receptor, importe))
            D.get_db().commit()
            quedan = fila["por_entregar"] - importe
            aj = D.ajustes()
            destino = f" a {aj['fondos']['nombre']}" if aj["fondos"] else ""
            telegram.enviar_en_segundo_plano(
                aj["telegram_token"], aj["telegram_chats"],
                f"💶 <b>{html.escape(aj['titulo'])}</b> · {html.escape(receptor or 'Sin nombre')} ha entregado "
                f"{euros(importe)}{html.escape(destino)}. Le quedan {euros(quedan)} por entregar.")
            flash(f"💶 Apuntado: {receptor} ha entregado {euros(importe)}{destino}. "
                  + (f"Le quedan {euros(quedan)}." if quedan else "Ya no le queda nada pendiente."), "ok")
        return redirect(url_for("admin") + "#fondos")

    @app.post("/admin/receptores/unir")
    @solo_admin
    def admin_unir_receptor():
        """Un nombre que ya no está en Ajustes (p. ej. «Lobo Larrazabal») pasa a ser de un organizador actual."""
        aj = D.ajustes()
        viejo, nuevo = request.form.get("viejo", ""), request.form.get("nuevo", "")
        if nuevo not in {r["nombre"] for r in aj["bizum"] + aj["mano"]}:
            flash("Elige con quién unirlo.", "error")
        else:
            n = D.unir_receptor(viejo, nuevo, aj)
            D.get_db().commit()
            flash(f"Unido: {n} reserva{'s' if n != 1 else ''} de «{viejo or 'sin indicar'}» ahora son de {nuevo}.", "ok")
        return redirect(url_for("admin") + "#fondos")

    @app.post("/admin/entregas/<int:eid>/borrar")
    @solo_admin
    def admin_entrega_borrar(eid):
        D.get_db().execute("DELETE FROM entregas WHERE id=?", (eid,))
        D.get_db().commit()
        flash("Entrega deshecha.", "ok")
        return redirect(url_for("admin") + "#fondos")

    @app.post("/admin/compra/<int:cid>/<accion>")
    @solo_admin
    def admin_compra(cid, accion):
        db = D.get_db()
        if accion == "confirmar":
            db.execute("UPDATE compras SET estado='confirmado', confirmado=? WHERE id=?",
                       (datetime.now().strftime("%Y-%m-%d %H:%M"), cid))
        elif accion == "rechazar":
            db.execute("UPDATE compras SET estado='rechazado', confirmado=NULL WHERE id=?", (cid,))
        elif accion == "pendiente":
            db.execute("UPDATE compras SET estado='pendiente', confirmado=NULL WHERE id=?", (cid,))
        elif accion == "borrar":
            db.execute("DELETE FROM compras WHERE id=?", (cid,))
        elif accion == "nota":
            db.execute("UPDATE compras SET nota=? WHERE id=?",
                       ((request.form.get("nota") or "")[:200], cid))
        else:
            abort(404)
        db.commit()
        return redirect(request.form.get("volver") or url_for("admin"))

    @app.post("/admin/compra/nueva")
    @solo_admin
    def admin_compra_nueva():
        """Alta manual (alguien que te da el dinero en mano y no usa la web)."""
        aj = D.ajustes()
        db = D.get_db()
        try:
            cantidad = int(request.form.get("cantidad", "0"))
        except ValueError:
            cantidad = 0
        pid = request.form.get("persona_id", type=int)
        nombre = " ".join((request.form.get("nombre") or "").split())[:60]
        pago = D.opcion_pago(aj, request.form.get("pago", "")) or aj["opciones_pago"][-1]
        if cantidad < 1 or (not pid and len(nombre) < 2):
            flash("Indica nombre (o persona existente) y número de papeletas.", "error")
            return redirect(url_for("admin"))
        if not pid:
            pid = db.execute("INSERT INTO personas (nombre, token, telefono) VALUES (?, ?, ?)",
                             (nombre, D.nuevo_token(), limpiar_telefono(request.form.get("telefono")))).lastrowid
        elif request.form.get("telefono", "").strip():
            db.execute("UPDATE personas SET telefono=? WHERE id=?", (limpiar_telefono(request.form.get("telefono")), pid))
        estado = "confirmado" if request.form.get("confirmada") else "pendiente"
        cur = db.execute("INSERT INTO compras (persona_id, cantidad, precio_cent, metodo, receptor, receptor_tel, "
                   "estado, confirmado, nota) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'alta manual')",
                   (pid, cantidad, aj["precio_cent"], pago["metodo"], pago["nombre"], pago["tel"], estado,
                    datetime.now().strftime("%Y-%m-%d %H:%M") if estado == "confirmado" else None))
        db.commit()
        session["ultima_alta"] = cur.lastrowid
        return redirect(url_for("admin", estado="todas"))

    @app.post("/admin/persona/<int:pid>")
    @solo_admin
    def admin_persona(pid):
        db = D.get_db()
        if request.form.get("accion") == "borrar":
            db.execute("DELETE FROM personas WHERE id=?", (pid,))
            flash("Persona y sus compras borradas.", "ok")
        else:
            nombre = " ".join((request.form.get("nombre") or "").split())[:60]
            if len(nombre) >= 2:
                db.execute("UPDATE personas SET nombre=? WHERE id=?", (nombre, pid))
            if "telefono" in request.form:
                db.execute("UPDATE personas SET telefono=? WHERE id=?", (limpiar_telefono(request.form.get("telefono")), pid))
        db.commit()
        return redirect(url_for("admin", estado=request.form.get("estado", "pendiente")) + "#personas")

    @app.get("/admin/premios")
    @solo_admin
    def admin_premios():
        tks = D.tickets()
        return render_template("admin/premios.html", premios=D.premios(), res=D.resumen(), tickets=tks,
                               total_tickets=sum(t["importe_cent"] or 0 for t in tks),
                               tickets_lotes=sum(t["importe_cent"] or 0 for t in tks if t["lote"]),
                               tickets_otros=sum(t["importe_cent"] or 0 for t in tks if not t["lote"]))

    @app.route("/admin/premios/nuevo", methods=["GET", "POST"])
    @app.route("/admin/premios/<int:pid>", methods=["GET", "POST"])
    @solo_admin
    def admin_premio(pid=None):
        db = D.get_db()
        premio = db.execute("SELECT * FROM premios WHERE id=?", (pid,)).fetchone() if pid else None
        if pid and not premio:
            abort(404)
        if request.method == "POST":
            if request.form.get("accion") == "borrar" and premio:
                borrar_foto(premio["foto"])
                db.execute("DELETE FROM premios WHERE id=?", (pid,))
                db.commit()
                flash("Lote borrado.", "ok")
                return redirect(url_for("admin_premios"))
            nombre = (request.form.get("nombre") or "").strip()[:120]
            descripcion = (request.form.get("descripcion") or "").strip()[:4000]
            precio = a_cent(request.form.get("precio"))
            orden = request.form.get("orden", type=int) or 0
            if not nombre or precio is None:
                flash("Pon un nombre y un precio válido (por ejemplo 35,90).", "error")
                return render_template("admin/premio.html", premio=premio, form=request.form)
            foto = premio["foto"] if premio else None
            nueva = guardar_foto(request.files.get("foto"))
            if nueva:
                borrar_foto(foto)
                foto = nueva
            elif request.form.get("quitar_foto"):
                borrar_foto(foto)
                foto = None
            con_ticket = 1 if request.form.get("con_ticket") else 0
            if premio:
                db.execute("UPDATE premios SET nombre=?, descripcion=?, precio_cent=?, foto=?, orden=?, con_ticket=? WHERE id=?",
                           (nombre, descripcion, precio, foto, orden, con_ticket, pid))
            else:
                if not orden:
                    orden = (db.execute("SELECT COALESCE(MAX(orden),0) FROM premios").fetchone()[0]) + 1
                db.execute("INSERT INTO premios (nombre, descripcion, precio_cent, foto, orden, con_ticket) VALUES (?,?,?,?,?,?)",
                           (nombre, descripcion, precio, foto, orden, con_ticket))
            db.commit()
            flash("Lote guardado.", "ok")
            return redirect(url_for("admin_premios"))
        return render_template("admin/premio.html", premio=premio, form={})

    # ---------------------------------------------------------------- tickets de compra
    def carpeta_tickets():
        return os.path.join(app.config["DATA_DIR"], "tickets")

    @app.post("/admin/premios/<int:pid>/duplicar")
    @solo_admin
    def admin_premio_duplicar(pid):
        """Copia un lote (nombre, descripción, precio y foto) tantas veces como se pida.
        Cada copia tiene su propia foto, su ticket sin marcar y va al final de la lista."""
        db = D.get_db()
        p = db.execute("SELECT * FROM premios WHERE id=?", (pid,)).fetchone()
        if not p:
            abort(404)
        copias_n = max(1, min(20, request.form.get("copias", type=int) or 1))
        carpeta = os.path.join(app.config["DATA_DIR"], "fotos")
        orden = db.execute("SELECT COALESCE(MAX(orden),0) FROM premios").fetchone()[0]
        for _ in range(copias_n):
            foto = None
            if p["foto"] and os.path.exists(os.path.join(carpeta, os.path.basename(p["foto"]))):
                foto = f"{uuid.uuid4().hex}.jpg"
                shutil.copyfile(os.path.join(carpeta, os.path.basename(p["foto"])), os.path.join(carpeta, foto))
            orden += 1
            db.execute("INSERT INTO premios (nombre, descripcion, precio_cent, foto, orden) VALUES (?,?,?,?,?)",
                       (p["nombre"], p["descripcion"], p["precio_cent"], foto, orden))
        db.commit()
        flash(f"«{p['nombre']}» duplicado {copias_n} {'veces' if copias_n != 1 else 'vez'}. "
              "Si los lotes iguales se compraron juntos, puedes marcar su ticket desde la lista.", "ok")
        return redirect(url_for("admin_premios"))

    @app.post("/admin/premios/<int:pid>/ticket")
    @solo_admin
    def admin_premio_ticket(pid):
        """Marca o desmarca a mano que el lote ya tiene su ticket."""
        D.get_db().execute("UPDATE premios SET con_ticket = 1 - con_ticket WHERE id=?", (pid,))
        D.get_db().commit()
        return redirect(url_for("admin_premios") + f"#lote-{pid}")

    @app.post("/admin/tickets")
    @solo_admin
    def admin_tickets_subir():
        ficheros = [f for f in request.files.getlist("tickets") if f and f.filename]
        if not ficheros:
            flash("Elige al menos un ticket (JPG, PNG o PDF).", "error")
            return redirect(url_for("admin_premios") + "#tickets")
        descripcion = (request.form.get("descripcion") or "").strip()[:200]
        importe = a_cent(request.form.get("importe")) if (request.form.get("importe") or "").strip() else None
        if importe is None and (request.form.get("importe") or "").strip():
            flash("Importe no válido (por ejemplo 35,90).", "error")
            return redirect(url_for("admin_premios") + "#tickets")
        db = D.get_db()
        validos = {r[0] for r in db.execute("SELECT id FROM premios")}
        premio_ids = sorted({int(x) for x in request.form.getlist("premio_id") if x.isdigit() and int(x) in validos})
        subidos = 0
        for f in ficheros:
            archivo, tipo = T.guardar(f, carpeta_tickets())
            if not archivo:
                flash(tipo, "error")
                continue
            tid = db.execute("INSERT INTO tickets (archivo, original, tipo, descripcion, importe_cent) "
                             "VALUES (?, ?, ?, ?, ?)",
                             (archivo, f.filename[:120], tipo, descripcion, importe if subidos == 0 else None)).lastrowid
            db.executemany("INSERT OR IGNORE INTO ticket_premios (ticket_id, premio_id) VALUES (?, ?)",
                           [(tid, p) for p in premio_ids])
            subidos += 1
        if subidos and premio_ids and request.form.get("marcar"):
            db.executemany("UPDATE premios SET con_ticket=1 WHERE id=?", [(p,) for p in premio_ids])
        db.commit()
        if subidos:
            flash(f"{subidos} ticket{'s' if subidos != 1 else ''} subido{'s' if subidos != 1 else ''}.", "ok")
        return redirect(url_for("admin_premios") + "#tickets")

    @app.get("/admin/tickets/<int:tid>")
    @solo_admin
    def admin_ticket(tid):
        t = D.get_db().execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
        if not t:
            abort(404)
        return send_from_directory(carpeta_tickets(), os.path.basename(t["archivo"]),
                                   mimetype="application/pdf" if t["tipo"] == "pdf" else "image/jpeg",
                                   download_name=f"ticket-{tid}.{t['tipo']}", max_age=0)

    @app.post("/admin/tickets/<int:tid>/borrar")
    @solo_admin
    def admin_ticket_borrar(tid):
        db = D.get_db()
        t = db.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
        if t:
            ruta = os.path.join(carpeta_tickets(), os.path.basename(t["archivo"]))
            if os.path.exists(ruta):
                os.remove(ruta)
            db.execute("DELETE FROM tickets WHERE id=?", (tid,))
            db.commit()
            flash("Ticket borrado.", "ok")
        return redirect(url_for("admin_premios") + "#tickets")

    @app.get("/admin/tickets.zip")
    @solo_admin
    def admin_tickets_zip():
        nombre = f"tickets-compra-{datetime.now().strftime('%Y%m%d')}.zip"
        datos = T.exportar(D.tickets(), carpeta_tickets(), D.ajustes()["titulo"], euros)
        return Response(datos, mimetype="application/zip", headers={
            "Content-Disposition": f"attachment; filename={nombre}", "Cache-Control": "no-store"})

    def guardar_premiado(db, pid, form):
        """entrega_<id>: pendiente | entregado | otro (se lo lleva otra persona: recogido_<id>)."""
        v = form.get(f"ganador_{pid}", type=int)
        modo = form.get(f"entrega_{pid}")
        recogido = " ".join((form.get(f"recogido_{pid}") or "").split())[:60] if (v and modo == "otro") else ""
        entregado = 1 if (v and modo in ("entregado", "otro")) else 0
        guardado = "" if (entregado or not v) else (form.get(f"guardado_{pid}") or "").strip()[:60]
        db.execute("UPDATE premios SET ganador_id=?, entregado=?, guardado=?, recogido_por=? WHERE id=?",
                   (v or None, entregado, guardado, recogido, pid))

    @app.post("/admin/sorteo/premio/<int:pid>")
    @solo_admin
    def admin_sorteo_premio(pid):
        """Guardado automático de un lote en cuanto se elige su premiado (sin pulsar «Guardar»)."""
        db = D.get_db()
        if not db.execute("SELECT 1 FROM premios WHERE id=?", (pid,)).fetchone():
            abort(404)
        guardar_premiado(db, pid, request.form)
        db.commit()
        return {"ok": True}

    @app.route("/admin/sorteo", methods=["GET", "POST"])
    @solo_admin
    def admin_sorteo():
        db = D.get_db()
        if request.method == "POST":
            accion = request.form.get("accion")
            if accion == "ganadores":
                for p in D.premios():
                    guardar_premiado(db, p["id"], request.form)
                flash("Ganadores guardados.", "ok")
            elif accion == "entregado":
                db.execute("UPDATE premios SET entregado=1, guardado='', recogido_por='' WHERE id=? AND ganador_id IS NOT NULL",
                           (request.form.get("premio_id", type=int),))
                flash("Marcado como entregado ✅", "ok")
                db.commit()
                return redirect(url_for("admin_sorteo") + "#ganadores")
            elif accion == "publicar":
                D.guardar_ajuste("publicar_ganadores", "1" if request.form.get("valor") == "1" else "0")
            elif accion == "azar":
                # Sorteo digital ponderado (por si no hay bolsa). Respeta los ya premiados.
                pid = request.form.get("premio_id", type=int)
                ya = {p["ganador_id"] for p in D.premios() if p["ganador_id"]}
                bolsa = []
                for pe in D.personas_con_totales():
                    if pe["id"] not in ya or request.form.get("repetir"):
                        bolsa += [pe["id"]] * pe["confirmadas"]
                if bolsa and pid:
                    db.execute("UPDATE premios SET ganador_id=? WHERE id=?",
                               (secrets.SystemRandom().choice(bolsa), pid))
                    flash("Papeleta sacada al azar.", "ok")
                else:
                    flash("No hay papeletas confirmadas disponibles.", "error")
            db.commit()
            return redirect(url_for("admin_sorteo"))
        personas = [p for p in D.personas_con_totales() if p["confirmadas"] > 0]
        premios = D.premios()
        # Ganadores agrupados por persona (a alguien le pueden tocar varios lotes)
        ganadores = {}
        for n, p in enumerate(premios, 1):
            if p["ganador_id"]:
                ganadores.setdefault(p["ganador_id"], []).append((n, p))
        lista = []
        if ganadores:
            filas = D.get_db().execute(
                f"SELECT * FROM personas WHERE id IN ({','.join('?' * len(ganadores))})", list(ganadores)).fetchall()
            por_id = {f["id"]: f for f in filas}
            for pid, lotes in ganadores.items():
                pe = por_id.get(pid)
                if pe:
                    lista.append({"persona": pe, "lotes": lotes,
                                  "wa": whatsapp_premio(pe, lotes),
                                  "pendiente": any(not p["entregado"] for _, p in lotes)})
            lista.sort(key=lambda g: g["lotes"][0][0])
        return render_template("admin/sorteo.html", premios=premios, personas=personas,
                               res=D.resumen(), ganadores=lista)

    @app.route("/admin/ajustes", methods=["GET", "POST"])
    @solo_admin
    def admin_ajustes():
        if request.method == "POST":
            accion = request.form.get("accion") or ""
            if accion.startswith("tg_"):
                session["tg_msgs"] = acciones_telegram(accion)
                return redirect(url_for("admin_ajustes") + "#telegram")
            if accion == "estado":
                D.guardar_ajuste("estado", "cerrada" if request.form.get("valor") == "cerrada" else "abierta")
                D.get_db().commit()
                flash("Estado de la venta actualizado.", "ok")
                return redirect(request.form.get("volver") or url_for("admin_ajustes"))
            precio = a_cent(request.form.get("precio"))
            if precio is None or precio <= 0:
                flash("Precio por papeleta no válido.", "error")
                return redirect(url_for("admin_ajustes"))
            D.guardar_ajuste("precio_cent", precio)
            for k, lim in (("titulo", 120), ("texto", 2000), ("fecha_sorteo", 80)):
                D.guardar_ajuste(k, (request.form.get(k) or "").strip()[:lim])
            # Cuenta atrás y cierre automático
            for k in ("cierre_dt", "sorteo_dt"):
                v = (request.form.get(k) or "").strip()[:16]
                D.guardar_ajuste(k, v if D.fecha_hora(v) else "")
            cuenta = request.form.get("cuenta_atras", "no")
            cuenta = cuenta if cuenta in ("no", "cierre", "sorteo") else "no"
            if cuenta != "no" and not D.fecha_hora(request.form.get(f"{cuenta}_dt", "")):
                flash("Para la cuenta atrás falta la fecha y hora " + ("del cierre." if cuenta == "cierre" else "del sorteo."), "error")
                cuenta = "no"
            D.guardar_ajuste("cuenta_atras", cuenta)
            D.guardar_ajuste("cierre_auto", "1" if request.form.get("cierre_auto") else "0")
            bizum = []
            for n, t in zip(request.form.getlist("bizum_nombre"), request.form.getlist("bizum_tel")):
                n, t = " ".join(n.split())[:40], " ".join(t.split())[:20]
                if n and t:
                    bizum.append({"nombre": n, "tel": t})
                elif n or t:
                    flash("Cada Bizum necesita nombre y teléfono; se ha ignorado una fila incompleta.", "error")
            nombres_mano = request.form.getlist("mano_nombre")
            tels_mano = request.form.getlist("mano_tel") + [""] * len(nombres_mano)
            mano = [{"nombre": " ".join(n.split())[:40], "tel": " ".join(t.split())[:20]}
                    for n, t in zip(nombres_mano, tels_mano) if n.strip()]
            nombres = {r["nombre"] for r in bizum + mano}
            fondos = " ".join((request.form.get("fondos") or "").split())
            D.guardar_ajuste("fondos", fondos if fondos in nombres else "")
            D.guardar_ajuste("bizum", json.dumps(bizum, ensure_ascii=False))
            D.guardar_ajuste("mano", json.dumps(mano, ensure_ascii=False))
            ubic = [{"nombre": " ".join(n.split())[:60]} for n in request.form.getlist("ubicacion") if n.strip()]
            D.guardar_ajuste("ubicaciones", json.dumps(ubic, ensure_ascii=False))
            prefijo = "".join(ch for ch in (request.form.get("prefijo") or "CESTA").upper() if ch.isalnum())[:10]
            D.guardar_ajuste("prefijo", prefijo or "CESTA")
            D.guardar_ajuste("max_por_compra", max(1, min(500, request.form.get("max_por_compra", type=int) or 50)))
            D.get_db().commit()
            flash("Ajustes guardados.", "ok")
            return redirect(url_for("admin_ajustes"))
        return render_template("admin/ajustes.html", tg_msgs=session.pop("tg_msgs", []))

    def acciones_telegram(accion):
        """Guarda los datos de Telegram del formulario y hace la acción pedida.
        Devuelve mensajes [(tipo, texto)] para enseñarlos junto a los botones."""
        f = request.form
        nuevo = (f.get("telegram_token") or "").strip().replace(" ", "")
        if f.get("telegram_quitar"):
            D.guardar_ajuste("telegram_token", "")
        elif nuevo:
            D.guardar_ajuste("telegram_token", nuevo[:100])
        D.guardar_ajuste("telegram_chats", ", ".join(telegram.chats_de(f.get("telegram_chats")))[:300])
        D.guardar_ajuste("telegram_copia", "1" if f.get("telegram_copia") else "0")
        D.get_db().commit()
        aj = D.ajustes()
        msgs = []
        if accion == "tg_guardar":
            msgs.append(("ok", "Ajustes de Telegram guardados."))
        elif not aj["telegram_token"]:
            msgs.append(("error", "Falta el token del bot. Pégalo arriba (te lo da @BotFather)."))
        elif accion == "tg_detectar":
            ok, res = telegram.detectar_chats(aj["telegram_token"])
            if not ok:
                msgs.append(("error", res))
            elif not res["chats"]:
                msgs.append(("info", f"El bot {res['bot']} funciona, pero no le ha llegado ningún mensaje todavía. "
                                     f"En Telegram abre {res['bot']}, pulsa Iniciar (o escribe /start) y vuelve a pulsar "
                                     f"Detectar chats. En un grupo, escribe /start@{res['bot'][1:]}."))
            else:
                actuales = telegram.chats_de(aj["telegram_chats"])
                nuevos = [c for c in res["chats"] if c not in actuales]
                if nuevos:
                    D.guardar_ajuste("telegram_chats", ", ".join(actuales + nuevos))
                    D.get_db().commit()
                for cid, nombre in res["chats"].items():
                    msgs.append(("ok", f"{nombre} → {cid}" + (" (añadido)" if cid in nuevos else " (ya estaba)")))
                msgs.append(("info", "Ahora pulsa «Enviar prueba». Quita de la lista los chats que no quieras."))
        elif not telegram.chats_de(aj["telegram_chats"]):
            msgs.append(("error", "No hay ningún chat. Pulsa «Detectar chats» primero."))
        elif accion == "tg_prueba":
            for chat, ok, det in telegram.enviar(aj["telegram_token"], aj["telegram_chats"],
                                                 f"✅ <b>{aj['titulo']}</b>\nLos avisos de nuevas reservas llegarán a este chat."):
                msgs.append(("ok" if ok else "error", f"Chat {chat}: " + ("mensaje enviado ✓" if ok else f"error: {det}")))
        elif accion == "tg_copia":
            from .nocturna import enviar_copia
            _, res = enviar_copia(app.config["DATA_DIR"], forzar=True)
            msgs += [("ok" if "✓" in m else "error", m) for m in res]
        return msgs

    def enviar_pdf(datos, nombre, con_hora=True):
        """Sin caché. Los PDF de imprimir llevan la hora en el nombre: los visores del móvil
        reabren el archivo antiguo si se descarga dos veces con el mismo nombre."""
        fichero = (f"{nombre}-{datetime.now().strftime('%Y%m%d-%H%M%S')}" if con_hora else nombre) + ".pdf"
        ascii_ = unicodedata.normalize("NFKD", fichero).encode("ascii", "ignore").decode() or "documento.pdf"
        return Response(datos, mimetype="application/pdf", headers={
            "Content-Disposition": f"inline; filename=\"{ascii_}\"; filename*=UTF-8''{quote(fichero)}",
            "Cache-Control": "no-store, max-age=0",
            "Pragma": "no-cache",
        })

    @app.get("/admin/papeletas.pdf")
    @solo_admin
    def admin_papeletas():
        personas = [p for p in D.personas_con_totales() if p["confirmadas"] > 0]
        return enviar_pdf(pdfs.pdf_papeletas(D.ajustes(), personas), "papeletas")

    @app.get("/admin/lotes.pdf")
    @solo_admin
    def admin_lotes_pdf():
        return enviar_pdf(pdfs.pdf_lotes_sobres(D.ajustes(), D.premios(),
                                                os.path.join(app.config["DATA_DIR"], "fotos")), "lotes-sobres")

    @app.get("/admin/copia.zip")
    @solo_admin
    def admin_copia():
        nombre = f"cestaola-copia-{datetime.now().strftime('%Y%m%d-%H%M')}.zip"
        return Response(copias.exportar(app.config["DATA_DIR"]), mimetype="application/zip",
                        headers={"Content-Disposition": f"attachment; filename={nombre}",
                                 "Cache-Control": "no-store"})

    FRASE_REINICIO = "EMPEZAR DE CERO"

    @app.post("/admin/reiniciar")
    @solo_admin
    def admin_reiniciar():
        """Deja la instalación lista para otro año: borra reservas y participantes (y, si se marca,
        fechas, lotes con sus fotos y tickets). Antes guarda una copia completa en el servidor."""
        escrito = " ".join((request.form.get("confirmacion") or "").split()).upper()
        if escrito != FRASE_REINICIO:
            flash(f"Para empezar de cero escribe exactamente «{FRASE_REINICIO}». No se ha borrado nada.", "error")
            return redirect(url_for("admin_ajustes") + "#reinicio")
        data_dir = app.config["DATA_DIR"]
        borrar_fechas = bool(request.form.get("fechas"))
        borrar_lotes = bool(request.form.get("lotes"))
        borrar_tickets = bool(request.form.get("tickets"))

        # 1) Copia previa (BD + fotos + tickets): si algo falla después, está a salvo
        previa = os.path.basename(copias.guardar_previa(data_dir, "empezar-de-cero"))

        # 2) Base de datos
        db = D.get_db()
        n_personas = db.execute("SELECT COUNT(*) FROM personas").fetchone()[0]
        n_compras = db.execute("SELECT COUNT(*) FROM compras").fetchone()[0]
        fotos_fuera, tickets_fuera, n_lotes, n_tickets = [], [], 0, 0
        db.execute("UPDATE premios SET ganador_id=NULL, entregado=0, guardado='', recogido_por=''")
        db.execute("DELETE FROM compras")
        db.execute("DELETE FROM personas")
        db.execute("DELETE FROM entregas")
        if borrar_tickets:
            tickets_fuera = [r[0] for r in db.execute("SELECT archivo FROM tickets")]
            n_tickets = len(tickets_fuera)
            db.execute("DELETE FROM ticket_premios")
            db.execute("DELETE FROM tickets")
        if borrar_lotes:
            fotos_fuera = [r[0] for r in db.execute("SELECT foto FROM premios WHERE foto IS NOT NULL")]
            n_lotes = db.execute("SELECT COUNT(*) FROM premios").fetchone()[0]
            db.execute("DELETE FROM ticket_premios")
            db.execute("DELETE FROM premios")
        # numeración desde 1 (los conceptos vuelven a PREFIJO-0001)
        db.execute("DELETE FROM sqlite_sequence WHERE name IN ('compras','personas','entregas'"
                   + (",'premios'" if borrar_lotes else "") + (",'tickets'" if borrar_tickets else "") + ")")
        D.guardar_ajuste("estado", "abierta")
        D.guardar_ajuste("publicar_ganadores", "0")
        if borrar_fechas:
            for k in ("cierre_dt", "sorteo_dt", "fecha_sorteo"):
                D.guardar_ajuste(k, "")
            D.guardar_ajuste("cuenta_atras", "no")
        db.commit()
        g.pop("aj", None)

        # 3) Archivos de las filas borradas (solo esos, no la carpeta a ciegas)
        for f in fotos_fuera:
            borrar_foto(f)
        for f in tickets_fuera:
            ruta = os.path.join(data_dir, "tickets", os.path.basename(f))
            if os.path.exists(ruta):
                os.remove(ruta)

        partes = [f"{n_personas} participante{'s' if n_personas != 1 else ''}",
                  f"{n_compras} reserva{'s' if n_compras != 1 else ''}"]
        if borrar_lotes:
            partes.append(f"{n_lotes} lote{'s' if n_lotes != 1 else ''}")
        if borrar_tickets:
            partes.append(f"{n_tickets} ticket{'s' if n_tickets != 1 else ''}")
        resumen = ", ".join(partes[:-1]) + " y " + partes[-1]
        aj = D.ajustes()
        telegram.enviar_en_segundo_plano(
            aj["telegram_token"], aj["telegram_chats"],
            f"🧹 <b>{aj['titulo']}</b> · Se ha empezado de cero ({resumen} borrados).\nCopia previa: copias/{previa}")
        flash(f"🧹 Todo a cero: {resumen} borrados y venta abierta. Lo de antes está guardado en el servidor en "
              f"copias/{previa}. Revisa el título, las fechas y el prefijo del concepto para la nueva edición.", "ok")
        return redirect(url_for("admin_ajustes"))

    @app.post("/admin/importar")
    @solo_admin
    def admin_importar():
        f = request.files.get("copia")
        if not f or not f.filename:
            flash("Elige el archivo .zip de la copia.", "error")
        elif request.form.get("confirmo") != "1":
            flash("Marca la casilla para confirmar que quieres sustituir todos los datos.", "error")
        else:
            ok, msg = copias.importar(app.config["DATA_DIR"], f.stream)
            if ok:
                D.init_db(app)          # adapta copias de versiones anteriores
                g.pop("aj", None)
            flash(msg, "ok" if ok else "error")
        return redirect(url_for("admin_ajustes") + "#copias")

    @app.get("/admin/exportar.csv")
    @solo_admin
    def admin_csv():
        rows = D.get_db().execute(
            "SELECT c.id, pe.nombre, c.cantidad, c.precio_cent, c.metodo, c.estado, c.creado, "
            "c.confirmado, c.nota, c.receptor, pe.telefono FROM compras c JOIN personas pe ON pe.id=c.persona_id ORDER BY c.id").fetchall()
        out = io.StringIO()
        w = csv.writer(out, delimiter=";")
        w.writerow(["concepto", "nombre", "telefono", "papeletas", "importe", "pago", "a quien", "estado", "fecha", "confirmado", "nota"])
        for r in rows:
            w.writerow([concepto(r["id"]), r["nombre"], r["telefono"], r["cantidad"],
                        f"{r['cantidad'] * r['precio_cent'] / 100:.2f}".replace(".", ","),
                        r["metodo"], r["receptor"], r["estado"], r["creado"], r["confirmado"] or "", r["nota"]])
        return Response("﻿" + out.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": "attachment; filename=cestaola.csv"})

    @app.errorhandler(400)
    @app.errorhandler(404)
    @app.errorhandler(413)
    def error(e):
        msg = getattr(e, "description", "") or "Algo ha ido mal."
        if e.code == 413:
            msg = "El archivo es demasiado grande (máximo 25 MB)."
        return render_template("error.html", codigo=e.code, mensaje=msg), e.code

    return app
