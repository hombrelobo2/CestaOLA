# SPDX-License-Identifier: GPL-3.0-or-later
# CestaOLA · Code por Hombrelobo
"""Acceso a SQLite: esquema, ajustes y consultas comunes."""
import json
import os
from datetime import datetime
import secrets
import sqlite3
from flask import current_app, g

SCHEMA = """
CREATE TABLE IF NOT EXISTS ajustes (
    clave TEXT PRIMARY KEY,
    valor TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS personas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nombre TEXT NOT NULL,
    token TEXT NOT NULL UNIQUE,
    telefono TEXT NOT NULL DEFAULT '',
    creado TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS compras (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    persona_id INTEGER NOT NULL REFERENCES personas(id) ON DELETE CASCADE,
    cantidad INTEGER NOT NULL CHECK (cantidad > 0),
    precio_cent INTEGER NOT NULL,
    metodo TEXT NOT NULL CHECK (metodo IN ('bizum','mano')),
    estado TEXT NOT NULL DEFAULT 'pendiente' CHECK (estado IN ('pendiente','confirmado','rechazado')),
    nota TEXT NOT NULL DEFAULT '',
    creado TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    confirmado TEXT,
    receptor TEXT NOT NULL DEFAULT '',
    receptor_tel TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS premios (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nombre TEXT NOT NULL,
    descripcion TEXT NOT NULL DEFAULT '',
    precio_cent INTEGER NOT NULL DEFAULT 0,
    foto TEXT,
    orden INTEGER NOT NULL DEFAULT 0,
    ganador_id INTEGER REFERENCES personas(id) ON DELETE SET NULL,
    con_ticket INTEGER NOT NULL DEFAULT 0,
    entregado INTEGER NOT NULL DEFAULT 0,   -- 1 = el ganador ya se lo ha llevado
    guardado TEXT NOT NULL DEFAULT '',      -- dónde queda mientras está pendiente
    recogido_por TEXT NOT NULL DEFAULT ''   -- si se lo llevó otra persona en su nombre
);

CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    archivo TEXT NOT NULL,              -- nombre en DATA_DIR/tickets
    original TEXT NOT NULL DEFAULT '',  -- nombre con el que se subió
    tipo TEXT NOT NULL,                 -- pdf | jpg | png
    descripcion TEXT NOT NULL DEFAULT '',
    importe_cent INTEGER,
    premio_id INTEGER REFERENCES premios(id) ON DELETE SET NULL,
    subido TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- Un ticket puede cubrir varios lotes (y un lote tener varios tickets)
CREATE TABLE IF NOT EXISTS ticket_premios (
    ticket_id INTEGER NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
    premio_id INTEGER NOT NULL REFERENCES premios(id) ON DELETE CASCADE,
    PRIMARY KEY (ticket_id, premio_id)
);

-- Dinero que cada organizador ya ha pasado al encargado de fondos (o ingresado)
CREATE TABLE IF NOT EXISTS entregas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    metodo TEXT NOT NULL CHECK (metodo IN ('bizum','mano')),
    receptor TEXT NOT NULL DEFAULT '',
    importe_cent INTEGER NOT NULL CHECK (importe_cent > 0),
    creado TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE INDEX IF NOT EXISTS idx_compras_persona ON compras(persona_id);
"""

DEFAULTS = {
    "titulo": "Sorteo de la Cesta",
    "texto": "¡Participa en el sorteo de la cesta de este año! Cada papeleta va a la bolsa con tu nombre.",
    "precio_cent": "200",
    "bizum": "[]",                # [{"nombre": "Ana", "tel": "600 111 222"}, ...]
    "mano": "[]",                 # [{"nombre": "Luis", "tel": "600 ..."}, ...] (tel opcional)
    "fondos": "",                 # nombre del encargado de fondos (uno de los de Bizum o en mano)
    "ubicaciones": "[]",          # dónde se guardan los premios pendientes: [{"nombre": "Despacho de Ana"}, ...]
    "prefijo": "CESTA",
    "max_por_compra": "50",
    "telegram_token": "",
    "telegram_chats": "",          # IDs separados por comas (personas o grupos)
    "telegram_copia": "0",         # 1 = enviar la copia .zip cada noche
    "telegram_copia_hash": "",     # huella de la última copia enviada (no se repite si no hay cambios)
    "fecha_sorteo": "",
    "cuenta_atras": "no",          # no | cierre | sorteo
    "cierre_dt": "",               # AAAA-MM-DDTHH:MM (hora del servidor)
    "sorteo_dt": "",
    "cierre_auto": "1",            # 1 = la venta se cierra sola al llegar a cierre_dt
    "estado": "abierta",          # abierta | cerrada
    "publicar_ganadores": "0",
}


def get_db():
    if "db" not in g:
        path = os.path.join(current_app.config["DATA_DIR"], "cestaola.db")
        g.db = sqlite3.connect(path)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


def close_db(_exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db(app):
    os.makedirs(app.config["DATA_DIR"], exist_ok=True)
    os.makedirs(os.path.join(app.config["DATA_DIR"], "fotos"), exist_ok=True)
    os.makedirs(os.path.join(app.config["DATA_DIR"], "tickets"), exist_ok=True)
    con = sqlite3.connect(os.path.join(app.config["DATA_DIR"], "cestaola.db"))
    con.execute("PRAGMA journal_mode = WAL")
    con.executescript(SCHEMA)
    # Migraciones de versiones anteriores
    cols_premios = {r[1] for r in con.execute("PRAGMA table_info(premios)")}
    if "con_ticket" not in cols_premios:
        con.execute("ALTER TABLE premios ADD COLUMN con_ticket INTEGER NOT NULL DEFAULT 0")
    if "entregado" not in cols_premios:
        con.execute("ALTER TABLE premios ADD COLUMN entregado INTEGER NOT NULL DEFAULT 0")
        con.execute("ALTER TABLE premios ADD COLUMN guardado TEXT NOT NULL DEFAULT ''")
    if "recogido_por" not in {r[1] for r in con.execute("PRAGMA table_info(premios)")}:
        con.execute("ALTER TABLE premios ADD COLUMN recogido_por TEXT NOT NULL DEFAULT ''")
    # tickets de la 1.2.0 (un solo lote) -> tabla de vínculos
    con.execute("INSERT OR IGNORE INTO ticket_premios (ticket_id, premio_id) "
                "SELECT t.id, t.premio_id FROM tickets t JOIN premios p ON p.id = t.premio_id")
    if "telefono" not in {r[1] for r in con.execute("PRAGMA table_info(personas)")}:
        con.execute("ALTER TABLE personas ADD COLUMN telefono TEXT NOT NULL DEFAULT ''")
    cols = {r[1] for r in con.execute("PRAGMA table_info(compras)")}
    if "receptor" not in cols:
        con.execute("ALTER TABLE compras ADD COLUMN receptor TEXT NOT NULL DEFAULT ''")
        con.execute("ALTER TABLE compras ADD COLUMN receptor_tel TEXT NOT NULL DEFAULT ''")
    viejo = dict(con.execute("SELECT clave, valor FROM ajustes WHERE clave IN ('bizum_telefono','bizum_titular')").fetchall())
    if viejo.get("bizum_telefono") and not con.execute("SELECT 1 FROM ajustes WHERE clave='bizum'").fetchone():
        lista = [{"nombre": viejo.get("bizum_titular") or "Bizum", "tel": viejo["bizum_telefono"]}]
        con.execute("INSERT INTO ajustes (clave, valor) VALUES ('bizum', ?)", (json.dumps(lista, ensure_ascii=False),))
        con.execute("UPDATE compras SET receptor=?, receptor_tel=? WHERE metodo='bizum' AND receptor=''",
                    (lista[0]["nombre"], lista[0]["tel"]))
    for k, v in DEFAULTS.items():
        con.execute("INSERT OR IGNORE INTO ajustes (clave, valor) VALUES (?, ?)", (k, v))
    con.commit()
    con.close()


def ajustes():
    rows = get_db().execute("SELECT clave, valor FROM ajustes").fetchall()
    a = dict(DEFAULTS)
    a.update({r["clave"]: r["valor"] for r in rows})
    a["precio_cent"] = int(a["precio_cent"] or 0)
    a["max_por_compra"] = int(a["max_por_compra"] or 50)
    ahora = datetime.now()
    cierre, sorteo = fecha_hora(a["cierre_dt"]), fecha_hora(a["sorteo_dt"])
    a["cerrada_auto"] = bool(a["estado"] == "abierta" and a["cierre_auto"] == "1" and cierre and ahora >= cierre)
    a["abierta"] = a["estado"] == "abierta" and not a["cerrada_auto"]
    a["cierre_txt"] = fecha_bonita(cierre) if cierre else ""
    a["cuenta"] = None
    objetivo = {"cierre": cierre, "sorteo": sorteo}.get(a["cuenta_atras"])
    if objetivo:
        a["cuenta"] = {
            "tipo": a["cuenta_atras"],
            "restante": max(0, int((objetivo - ahora).total_seconds())),
            "texto": "para el cierre de la venta" if a["cuenta_atras"] == "cierre" else "para el sorteo",
            "fin": "¡La venta de papeletas ha terminado!" if a["cuenta_atras"] == "cierre" else "¡Es la hora del sorteo! 🍀",
            "cuando": fecha_bonita(objetivo),
        }
    a["publicar_ganadores"] = a["publicar_ganadores"] == "1"
    a["bizum"] = _lista(a["bizum"], ("nombre", "tel"))
    a["mano"] = _lista(a["mano"], ("nombre",), opcionales=("tel",))
    a["fondos"] = encargado_fondos(a)
    a["ubicaciones"] = [u["nombre"] for u in _lista(a["ubicaciones"], ("nombre",))]
    a["opciones_pago"] = opciones_pago(a)
    return a


def _lista(texto, campos, opcionales=()):
    try:
        datos = json.loads(texto or "[]")
    except ValueError:
        return []
    return [{c: str(d.get(c, "")).strip() for c in campos + tuple(opcionales)} for d in datos
            if isinstance(d, dict) and all(str(d.get(c, "")).strip() for c in campos)]


def telefono_receptor(a, nombre):
    """Móvil de un organizador por su nombre (primero Bizum, luego en mano). '' si no hay."""
    for r in a["bizum"] + a["mano"]:
        if r["nombre"] == nombre and r.get("tel"):
            return r["tel"]
    return ""


def encargado_fondos(a):
    """{'nombre', 'tel'} del encargado de fondos, o None si no hay (o ya no está en la lista)."""
    nombre = (a.get("fondos") if isinstance(a.get("fondos"), str) else "") or ""
    if not nombre or nombre not in {r["nombre"] for r in a["bizum"] + a["mano"]}:
        return None
    return {"nombre": nombre, "tel": telefono_receptor(a, nombre)}


def opciones_pago(a):
    """Formas de pago que ve el participante: un Bizum por receptor y un 'en mano' por persona."""
    ops = [{"clave": f"bizum:{i}", "metodo": "bizum", "nombre": b["nombre"], "tel": b["tel"]}
           for i, b in enumerate(a["bizum"])]
    if a["mano"]:
        ops += [{"clave": f"mano:{i}", "metodo": "mano", "nombre": m["nombre"], "tel": ""}
                for i, m in enumerate(a["mano"])]
    else:
        ops.append({"clave": "mano:", "metodo": "mano", "nombre": "", "tel": ""})
    return ops


def opcion_pago(a, clave):
    for o in a["opciones_pago"]:
        if o["clave"] == clave:
            return o
    return None


def por_receptor(a=None):
    """Cuánto dinero tiene (o debe recibir) cada organizador, cuánto ha entregado ya y cuánto le queda
    por entregar. Agrupa por persona, aunque haya cobrado de varias formas (Bizum y en mano).
    El encargado de fondos no entrega a nadie: lo suyo ya está en caja."""
    a = a or ajustes()
    db = get_db()
    entregado = {r["receptor"]: r["total"] for r in db.execute(
        "SELECT receptor, SUM(importe_cent) AS total FROM entregas GROUP BY receptor")}
    actuales = {r["nombre"] for r in a["bizum"] + a["mano"]}
    fondos = a["fondos"]["nombre"] if a["fondos"] else None
    filas = []
    for r in db.execute(
        """
        SELECT receptor,
          group_concat(DISTINCT metodo) AS metodos,
          COALESCE(SUM(CASE WHEN estado='confirmado' THEN cantidad*precio_cent END),0) AS confirmado,
          COALESCE(SUM(CASE WHEN estado='pendiente' THEN cantidad*precio_cent END),0) AS pendiente,
          COUNT(CASE WHEN estado='pendiente' THEN 1 END) AS n_pend,
          COALESCE(SUM(CASE WHEN estado='confirmado' THEN cantidad END),0) AS papeletas
        FROM compras WHERE estado != 'rechazado'
        GROUP BY receptor ORDER BY receptor COLLATE NOCASE
        """
    ):
        d = dict(r)
        d["metodos"] = sorted(set((d["metodos"] or "").split(",")) - {""})
        d["metodo"] = d["metodos"][0] if d["metodos"] else "mano"
        d["encargado"] = bool(fondos and d["receptor"] == fondos)
        d["antiguo"] = bool(d["receptor"]) and d["receptor"] not in actuales
        d["entregado"] = entregado.get(d["receptor"], 0)
        d["por_entregar"] = 0 if d["encargado"] else max(0, d["confirmado"] - d["entregado"])
        d["tel"] = telefono_receptor(a, d["receptor"]) if d["receptor"] else ""
        filas.append(d)
    return filas


def unir_receptor(viejo, nuevo, a=None):
    """Pasa las reservas (y entregas) de un nombre de organizador antiguo a uno actual.
    Si el destino es el encargado de fondos, sus entregas sobran: lo suyo ya está en caja."""
    a = a or ajustes()
    db = get_db()
    n = db.execute("UPDATE compras SET receptor=?, receptor_tel=? WHERE receptor=?",
                   (nuevo, telefono_receptor(a, nuevo), viejo)).rowcount
    if a["fondos"] and a["fondos"]["nombre"] == nuevo:
        db.execute("DELETE FROM entregas WHERE receptor=?", (viejo,))
    else:
        db.execute("UPDATE entregas SET receptor=? WHERE receptor=?", (nuevo, viejo))
    return n


def entregas():
    return get_db().execute("SELECT * FROM entregas ORDER BY id DESC").fetchall()


DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre",
         "octubre", "noviembre", "diciembre"]


def fecha_hora(texto):
    try:
        return datetime.strptime(texto or "", "%Y-%m-%dT%H:%M")
    except ValueError:
        return None


def fecha_bonita(d):
    """datetime -> 'miércoles 23 de diciembre, 14:30'"""
    return f"{DIAS[d.weekday()]} {d.day} de {MESES[d.month - 1]}, {d:%H:%M}"


def guardar_ajuste(clave, valor):
    get_db().execute(
        "INSERT INTO ajustes (clave, valor) VALUES (?, ?) "
        "ON CONFLICT(clave) DO UPDATE SET valor = excluded.valor",
        (clave, str(valor)),
    )


def nuevo_token():
    return secrets.token_urlsafe(16)


def persona_por_token(token):
    if not token:
        return None
    return get_db().execute("SELECT * FROM personas WHERE token = ?", (token,)).fetchone()


def premios():
    return get_db().execute(
        "SELECT p.*, pe.nombre AS ganador_nombre FROM premios p "
        "LEFT JOIN personas pe ON pe.id = p.ganador_id ORDER BY p.orden, p.id"
    ).fetchall()


def personas_con_totales():
    """Cada persona con sus papeletas confirmadas, pendientes y lo pagado."""
    return get_db().execute(
        """
        SELECT pe.*,
          COALESCE(SUM(CASE WHEN c.estado='confirmado' THEN c.cantidad END),0) AS confirmadas,
          COALESCE(SUM(CASE WHEN c.estado='pendiente' THEN c.cantidad END),0) AS pendientes,
          COALESCE(SUM(CASE WHEN c.estado='confirmado' THEN c.cantidad*c.precio_cent END),0) AS pagado_cent,
          COUNT(c.id) AS n_compras
        FROM personas pe LEFT JOIN compras c ON c.persona_id = pe.id
        GROUP BY pe.id ORDER BY pe.nombre COLLATE NOCASE
        """
    ).fetchall()


def resumen():
    db = get_db()
    r = db.execute(
        """
        SELECT
          COALESCE(SUM(CASE WHEN estado='confirmado' THEN cantidad*precio_cent END),0) AS recaudado,
          COALESCE(SUM(CASE WHEN estado='pendiente' THEN cantidad*precio_cent END),0) AS pendiente,
          COALESCE(SUM(CASE WHEN estado='confirmado' THEN cantidad END),0) AS papeletas,
          COALESCE(SUM(CASE WHEN estado='pendiente' THEN cantidad END),0) AS papeletas_pend,
          COUNT(DISTINCT CASE WHEN estado='confirmado' THEN persona_id END) AS personas
        FROM compras
        """
    ).fetchone()
    coste = db.execute("SELECT COALESCE(SUM(precio_cent),0) FROM premios").fetchone()[0]
    d = dict(r)
    d["coste"] = coste
    d["balance"] = d["recaudado"] - coste
    return d


def tickets():
    return get_db().execute(
        "SELECT t.*, (SELECT group_concat(nombre, ' + ') FROM "
        "  (SELECT p.nombre FROM ticket_premios tp JOIN premios p ON p.id = tp.premio_id "
        "   WHERE tp.ticket_id = t.id ORDER BY p.orden, p.id)) AS lote "
        "FROM tickets t ORDER BY t.subido, t.id"
    ).fetchall()

