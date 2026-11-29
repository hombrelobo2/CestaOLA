# SPDX-License-Identifier: GPL-3.0-or-later
# CestaOLA · Code por Hombrelobo
"""Exportar e importar todos los datos (base de datos + fotos) en un .zip."""
import hashlib
import io
import os
import sqlite3
import tempfile
import zipfile
from datetime import datetime

TABLAS = {"ajustes", "personas", "compras", "premios"}
CARPETAS = ("fotos", "tickets")          # archivos que acompañan a la base de datos
EXTENSIONES = (".jpg", ".jpeg", ".png", ".webp", ".pdf")


def exportar(data_dir):
    """Devuelve los bytes de un .zip con una copia coherente de la base de datos y las fotos."""
    buf = io.BytesIO()
    with tempfile.TemporaryDirectory() as tmp:
        copia = os.path.join(tmp, "cestaola.db")
        src = sqlite3.connect(os.path.join(data_dir, "cestaola.db"))
        dst = sqlite3.connect(copia)
        src.backup(dst)               # copia en caliente, segura aunque haya gente usando la web
        dst.close(); src.close()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(copia, "cestaola.db")
            for carpeta in CARPETAS:
                ruta = os.path.join(data_dir, carpeta)
                if not os.path.isdir(ruta):
                    continue
                for f in sorted(os.listdir(ruta)):
                    if os.path.isfile(os.path.join(ruta, f)):
                        z.write(os.path.join(ruta, f), f"{carpeta}/{f}", compress_type=zipfile.ZIP_STORED)
            z.writestr("LEEME.txt", "Copia de CestaOLA del " + datetime.now().strftime("%d/%m/%Y %H:%M")
                       + ".\nIncluye la base de datos, las fotos de los lotes y los tickets de compra."
                       + "\nPara restaurarla: panel de admin > Ajustes > Importar copia.\n")
    return buf.getvalue()


def guardar_previa(data_dir, motivo):
    """Guarda en DATA_DIR/copias/antes-de-<motivo>-AAAAMMDD-HHMMSS.zip todo lo que hay ahora.
    Devuelve la ruta del archivo."""
    dir_copias = os.path.join(data_dir, "copias")
    os.makedirs(dir_copias, exist_ok=True)
    ruta = os.path.join(dir_copias, f"antes-de-{motivo}-{datetime.now().strftime('%Y%m%d-%H%M%S')}.zip")
    with open(ruta, "wb") as f:
        f.write(exportar(data_dir))
    return ruta


def importar(data_dir, fichero):
    """Sustituye todos los datos por los del .zip. Antes guarda una copia automática.
    Devuelve (ok, mensaje)."""
    try:
        z = zipfile.ZipFile(fichero)
    except zipfile.BadZipFile:
        return False, "El archivo no es un .zip válido."
    nombres = z.namelist()
    if "cestaola.db" not in nombres:
        return False, "El .zip no contiene cestaola.db. ¿Es una copia exportada desde CestaOLA?"

    with tempfile.TemporaryDirectory() as tmp:
        nueva = os.path.join(tmp, "nueva.db")
        with open(nueva, "wb") as f:
            f.write(z.read("cestaola.db"))
        try:
            con = sqlite3.connect(nueva)
            tablas = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            integra = con.execute("PRAGMA integrity_check").fetchone()[0]
            n = con.execute("SELECT COUNT(*) FROM compras").fetchone()[0] if "compras" in tablas else 0
            con.close()
        except sqlite3.DatabaseError:
            return False, "cestaola.db está dañada o no es una base de datos."
        if not TABLAS <= tablas:
            return False, "La base de datos no es de CestaOLA (faltan tablas)."
        if integra != "ok":
            return False, "La base de datos está dañada (integrity_check)."

        # Copia automática de lo que hay ahora, por si acaso
        previa = guardar_previa(data_dir, "importar")

        # Base de datos: se vuelca dentro de la actual (seguro con la web en marcha)
        src = sqlite3.connect(nueva)
        dst = sqlite3.connect(os.path.join(data_dir, "cestaola.db"))
        src.backup(dst)
        dst.close(); src.close()

    # Fotos y tickets: se sustituyen por los del .zip
    cuenta = {}
    for carpeta in CARPETAS:
        destino = os.path.join(data_dir, carpeta)
        os.makedirs(destino, exist_ok=True)
        for f in os.listdir(destino):
            if os.path.isfile(os.path.join(destino, f)):
                os.remove(os.path.join(destino, f))
        cuenta[carpeta] = 0
        for nombre in nombres:
            if nombre.startswith(carpeta + "/") and not nombre.endswith("/"):
                base = os.path.basename(nombre)
                if base and not base.startswith(".") and base.lower().endswith(EXTENSIONES):
                    with open(os.path.join(destino, base), "wb") as f:
                        f.write(z.read(nombre))
                    cuenta[carpeta] += 1
    n_fotos = cuenta["fotos"]
    return True, (f"Copia importada: {n} reservas, {n_fotos} fotos y {cuenta['tickets']} tickets. "
                  f"Lo que había antes está guardado en el servidor en copias/{os.path.basename(previa)}.")


def resumen(data_dir):
    con = sqlite3.connect(os.path.join(data_dir, "cestaola.db"))
    n = con.execute("SELECT COUNT(*) FROM compras WHERE estado!='rechazado'").fetchone()[0]
    p = con.execute("SELECT COALESCE(SUM(cantidad),0) FROM compras WHERE estado='confirmado'").fetchone()[0]
    con.close()
    return n, p


def huella(data_dir):
    """Cambia si cambian los datos o las fotos (para no mandar copias repetidas)."""
    h = hashlib.sha256()
    con = sqlite3.connect(os.path.join(data_dir, "cestaola.db"))
    for linea in con.iterdump():
        if "telegram_" not in linea:      # la huella y los ajustes de Telegram no cuentan como cambios
            h.update(linea.encode())
    con.close()
    for carpeta in CARPETAS:
        ruta = os.path.join(data_dir, carpeta)
        if os.path.isdir(ruta):
            for f in sorted(os.listdir(ruta)):
                h.update(f"{carpeta}/{f}".encode())
    return h.hexdigest()
