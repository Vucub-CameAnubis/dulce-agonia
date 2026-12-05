import csv
import io
import math
import os
import sqlite3
from datetime import datetime, timedelta
from functools import wraps
from flask import (
    Flask,
    Response,
    render_template,
    request,
    jsonify,
    session,
    redirect,
    url_for,
    flash,
)
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "dulce-agonia-clave-secreta-2026")
DB_PATH = os.environ.get("DB_PATH", "dulce_agonia.db")


def get_db():
    dirname = os.path.dirname(DB_PATH)
    if dirname:
        os.makedirs(dirname, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    return conn


def canonical_role(user_role):
    if not user_role:
        return ""
    u = user_role.strip().lower()
    mapping = {
        "propietario": "Propietario",
        "admin": "Propietario",
        "gerente de producción": "Gerente de producción",
        "gerente de produccion": "Gerente de producción",
        "panadero": "Gerente de producción",
        "produccion": "Gerente de producción",
        "encargado de sucursal": "Encargado de sucursal",
        "encargado": "Encargado de sucursal",
        "cajero": "Cajero",
        "administración/rh": "Administración/RH",
        "administracion/rh": "Administración/RH",
        "rh": "Administración/RH",
    }
    return mapping.get(u, user_role.strip())


def check_has_role(user_role, allowed_roles):
    if not user_role:
        return False
    u = canonical_role(user_role)
    allowed = {canonical_role(r) for r in allowed_roles}
    return u in allowed


@app.context_processor
def inject_global_data():
    notificaciones = []
    solicitudes_count = 0
    rol_actual = canonical_role(session.get("rol") or session.get("user_role"))

    if "user_id" in session:
        try:
            conn = get_db()

            # 1. Alertas de insumos críticos (RN05)
            if rol_actual in ("Propietario", "Gerente de producción", "Encargado de sucursal"):
                insumos_bajos = conn.execute(
                    "SELECT nombre, stock_actual, unidad_medida FROM insumos WHERE stock_actual <= stock_minimo"
                ).fetchall()
                for ins in insumos_bajos:
                    notificaciones.append({
                        "tipo": "alerta",
                        "icono": "⚠️",
                        "titulo": f"Insumo bajo: {ins['nombre']}",
                        "detalle": f"Quedan solo {round(ins['stock_actual'], 1)} {ins['unidad_medida']}.",
                    })

            # 2. Solicitudes de horas extra pendientes (RN06)
            pendientes = conn.execute(
                "SELECT COUNT(*) FROM solicitudes_horas_extra WHERE estado = 'Pendiente'"
            ).fetchone()[0]
            solicitudes_count = pendientes
            if pendientes > 0 and rol_actual in ("Propietario", "Gerente de producción", "Administración/RH"):
                notificaciones.append({
                    "tipo": "info",
                    "icono": "🕒",
                    "titulo": f"{pendientes} solicitud(es) de horas extra",
                    "detalle": "Pendientes de autorización gerencial (RN06).",
                })

            # 3. Cortes con diferencia que requieren investigación (RN03)
            if rol_actual in ("Propietario", "Encargado de sucursal"):
                dif_cortes = conn.execute(
                    """
                    SELECT c.id, s.nombre AS sucursal, c.diferencia
                    FROM cortes_caja c
                    JOIN sucursales s ON s.id = c.sucursal_id
                    WHERE c.requiere_investigacion = 1
                    ORDER BY c.id DESC LIMIT 2
                    """
                ).fetchall()
                for dc in dif_cortes:
                    notificaciones.append({
                        "tipo": "alerta",
                        "icono": "🔎",
                        "titulo": f"Diferencia en corte #{dc['id']} ({dc['sucursal']})",
                        "detalle": f"Diferencia de ${dc['diferencia']:+.2f}. Revisión requerida (RN03).",
                    })

            # 4. Última venta registrada
            if rol_actual in ("Propietario", "Encargado de sucursal", "Cajero"):
                ultima_venta = conn.execute(
                    "SELECT id, total, strftime('%H:%M', datetime(creado_en, 'localtime')) AS hora FROM ventas ORDER BY id DESC LIMIT 1"
                ).fetchone()
                if ultima_venta:
                    notificaciones.append({
                        "tipo": "exito",
                        "icono": "🛒",
                        "titulo": f"Venta #{ultima_venta['id']:04d} cobrada",
                        "detalle": f"Cobro de ${ultima_venta['total']:.2f} a las {ultima_venta['hora']}.",
                    })

            conn.close()
        except Exception:
            pass

    return {
        "rol_actual": rol_actual,
        "solicitudes_pendientes_count": solicitudes_count,
        "notificaciones_lista": notificaciones,
        "notificaciones_count": len(notificaciones),
    }


def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if "user_id" not in session:
            if request.path.startswith("/api/"):
                return jsonify({"ok": False, "error": "Sesión expirada. Inicia sesión nuevamente."}), 401
            return redirect(url_for("login", next=request.path))
        return f(*args, **kwargs)

    return decorated_function


def role_required(*roles):
    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            if "user_id" not in session:
                if request.path.startswith("/api/"):
                    return jsonify({"ok": False, "error": "Sesión no iniciada."}), 401
                return redirect(url_for("login", next=request.path))
            user_rol = canonical_role(session.get("rol") or session.get("user_role"))
            if not check_has_role(user_rol, roles):
                if request.path.startswith("/api/"):
                    return jsonify({
                        "ok": False,
                        "error": f"Acceso denegado: tu rol ('{user_rol}') no tiene permiso para realizar esta acción."
                    }), 403
                flash(f"Tu rol ('{user_rol}') no tiene autorización para acceder a este módulo.", "warning")
                if user_rol == "Gerente de producción":
                    return redirect(url_for("produccion"))
                elif user_rol == "Cajero":
                    return redirect(url_for("ventas_pos"))
                return redirect(url_for("resumen"))
            return f(*args, **kwargs)

        return decorated_function

    return decorator


def ensure_column(cur, table, column, definition):
    cols = [c[1] for c in cur.execute(f"PRAGMA table_info({table})").fetchall()]
    if column not in cols:
        cur.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def recalcular_costo_receta(cur, receta_id):
    row = cur.execute(
        """
        SELECT COALESCE(SUM(ri.cantidad * COALESCE(i.costo_unitario, 0)), 0) AS total
        FROM receta_ingredientes ri
        JOIN insumos i ON i.id = ri.insumo_id
        WHERE ri.receta_id = ?
        """,
        (receta_id,),
    ).fetchone()
    costo = round(float(row["total"] or 0.0), 2)
    if costo > 0:
        cur.execute("UPDATE recetas SET costo_lote = ? WHERE id = ?", (costo, receta_id))
    return costo


def init_db():
    conn = get_db()
    sql_path = os.path.join(os.path.dirname(__file__), "database.sql")
    with open(sql_path, "r", encoding="utf-8") as f:
        conn.executescript(f.read())

    cur = conn.cursor()

    # 1. Migraciones seguras para bases existentes
    ensure_column(cur, "ventas", "empleado_id", "INTEGER REFERENCES empleados(id)")
    ensure_column(cur, "ventas", "corte_id", "INTEGER REFERENCES cortes_caja(id)")
    ensure_column(cur, "ventas", "nota_correccion", "TEXT")

    ensure_column(cur, "cortes_caja", "empleado_id", "INTEGER REFERENCES empleados(id)")
    ensure_column(cur, "cortes_caja", "requiere_investigacion", "INTEGER NOT NULL DEFAULT 0")

    ensure_column(cur, "usuarios", "empleado_id", "INTEGER REFERENCES empleados(id)")

    ensure_column(cur, "asistencias", "hora_salida", "TEXT")
    ensure_column(cur, "asistencias", "horas_extra", "REAL DEFAULT 0.0")

    ensure_column(cur, "sucursales", "latitud", "REAL")
    ensure_column(cur, "sucursales", "longitud", "REAL")
    ensure_column(cur, "sucursales", "distancia_planta_km", "REAL DEFAULT 0.0")
    ensure_column(cur, "sucursales", "ruta_distribucion", "TEXT DEFAULT 'Ruta Oriente'")
    ensure_column(cur, "sucursales", "franquicia_id", "INTEGER REFERENCES franquicias(id)")
    ensure_column(cur, "sucursales", "estado", "TEXT NOT NULL DEFAULT 'Activa'")

    ensure_column(cur, "productos", "especificaciones", "TEXT DEFAULT ''")
    ensure_column(cur, "recetas", "especificaciones", "TEXT DEFAULT ''")

    ensure_column(cur, "solicitudes_horas_extra", "autorizado_por", "INTEGER REFERENCES usuarios(id)")
    ensure_column(cur, "periodos_nomina", "total_descuentos", "REAL NOT NULL DEFAULT 0.0")
    ensure_column(cur, "detalle_nomina_empleados", "descuentos", "REAL NOT NULL DEFAULT 0.0")

    # 2. Registro de marca y franquicias semilla (RF11, RN09)
    if cur.execute("SELECT COUNT(*) FROM registro_marca").fetchone()[0] == 0:
        cur.execute(
            """
            INSERT INTO registro_marca (nombre_marca, numero_registro, estatus, especificacion_estrella)
            VALUES (?, ?, ?, ?)
            """,
            (
                "Dulce Agonía",
                "IMPI-2026-041892",
                "Registrada",
                "Cuernos rellenos de higo (28g relleno artesanal) y chocolate semiamargo 60%, horneado 185°C por 18 min.",
            ),
        )

    if cur.execute("SELECT COUNT(*) FROM franquicias").fetchone()[0] == 0:
        cur.executemany(
            "INSERT INTO franquicias (franquiciatario, contrato, estado, firmado_propietario) VALUES (?, ?, ?, ?)",
            [
                ("Grupo Repostero Oriente S.A.", "FRQ-DA-2026-001", "Vigente", 1),
                ("Inversiones Panaderas del Sur", "FRQ-DA-2026-002", "En trámite", 0),
            ],
        )

    # 3. Nombres, distancias y rutas oficiales de sucursales (Caso 3, RF12, RN10)
    cur.execute("UPDATE sucursales SET nombre = 'Centro-Oriente', direccion = 'Av. Principal #124, Zona Centro-Oriente', distancia_planta_km = 3.2, ruta_distribucion = 'Ruta 1 · Centro', estado = 'Activa' WHERE nombre IN ('Centro', 'Sucursal Centro') OR id = 1")
    cur.execute("UPDATE sucursales SET nombre = 'Las Palmas', direccion = 'Calzada Oriente #1250, Col. Las Palmas', distancia_planta_km = 0.5, ruta_distribucion = 'Planta Matriz', estado = 'Activa' WHERE nombre IN ('Las Flores', 'Sucursal Las Flores') OR id = 2")
    cur.execute("UPDATE sucursales SET nombre = 'San Miguel', direccion = 'Blvd. Oriente #207, San Miguel', distancia_planta_km = 6.8, ruta_distribucion = 'Ruta 2 · Sur-Oriente', estado = 'Activa' WHERE nombre IN ('San Miguel', 'Sucursal San Miguel') OR id = 3")
    cur.execute("UPDATE sucursales SET nombre = 'Villa Verde', direccion = 'Paseo del Lago #61, Villa Verde', distancia_planta_km = 9.4, ruta_distribucion = 'Ruta 3 · Norte-Oriente', estado = 'Activa' WHERE nombre IN ('La Alameda', 'Sucursal La Alameda') OR id = 4")
    cur.execute("UPDATE sucursales SET nombre = 'Plaza Comercial (Proyectada)', direccion = 'Plaza Comercial Oriente km 15', distancia_planta_km = 15.0, ruta_distribucion = 'Ruta 4 · Expansión Plaza Oriente', estado = 'Proyectada' WHERE nombre IN ('Sucursal Santa Fe', 'Plaza Comercial (Proyectada)') OR id = 5")

    cur.execute("UPDATE empleados SET area = 'Centro-Oriente' WHERE area IN ('Centro', 'Sucursal Centro')")
    cur.execute("UPDATE empleados SET area = 'Las Palmas' WHERE area IN ('Las Flores', 'Sucursal Las Flores')")
    cur.execute("UPDATE empleados SET area = 'Villa Verde' WHERE area IN ('La Alameda', 'Sucursal La Alameda')")

    if cur.execute("SELECT COUNT(*) FROM sucursales").fetchone()[0] == 0:
        cur.executemany(
            """
            INSERT INTO sucursales (nombre, direccion, piezas_semana, ventas_semana, crecimiento, meta_porcentaje, latitud, longitud, distancia_planta_km, ruta_distribucion, estado)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                ("Centro-Oriente", "Av. Principal #124, Zona Centro-Oriente", 3820, 28460, 14.2, 94, 19.4326, -99.1332, 3.2, "Ruta 1 · Centro", "Activa"),
                ("Las Palmas", "Calzada Oriente #1250, Col. Las Palmas", 3510, 26180, 11.8, 87, 19.4204, -99.1018, 0.5, "Planta Matriz", "Activa"),
                ("San Miguel", "Blvd. Oriente #207, San Miguel", 3190, 23720, 9.4, 79, 19.3892, -99.1105, 6.8, "Ruta 2 · Sur-Oriente", "Activa"),
                ("Villa Verde", "Paseo del Lago #61, Villa Verde", 2950, 21940, 7.1, 73, 19.4615, -99.1062, 9.4, "Ruta 3 · Norte-Oriente", "Activa"),
                ("Plaza Comercial (Proyectada)", "Plaza Comercial Oriente km 15", 0, 0, 0.0, 0, 19.3847, -99.0825, 15.0, "Ruta 4 · Expansión Plaza Oriente", "Proyectada"),
            ],
        )

    coordenadas_default = {
        1: (19.4326, -99.1332),
        2: (19.4204, -99.1018),
        3: (19.3892, -99.1105),
        4: (19.4615, -99.1062),
        5: (19.3847, -99.0825),
    }
    for suc_id, (lat, lng) in coordenadas_default.items():
        cur.execute(
            "UPDATE sucursales SET latitud = ?, longitud = ? WHERE id = ? AND (latitud IS NULL OR longitud IS NULL)",
            (lat, lng, suc_id),
        )

    # 4. Productos oficiales (RF01, RF10)
    if cur.execute("SELECT COUNT(*) FROM productos").fetchone()[0] == 0:
        cur.executemany(
            "INSERT INTO productos (nombre, categoria, precio, stock, especificaciones) VALUES (?, ?, ?, ?, ?)",
            [
                ("Cuerno relleno de higo", "Producto estrella", 28.00, 45, "Producto estrella franquicia: masa hojaldrada con 28g de conserva natural de higo."),
                ("Cuerno de chocolate", "Producto estrella", 26.00, 38, "Producto estrella franquicia: relleno de chocolate semiamargo 60% cacao."),
                ("Concha tradicional", "Pan dulce", 16.00, 80, "Corteza de vainilla o chocolate, peso estándar 75g."),
                ("Bolillo artesanal", "Pan blanco", 6.50, 120, "Horneado de madrugada, corteza crujiente 70g."),
                ("Telera rústica", "Pan blanco", 7.00, 95, "Miga suave tradicional, peso estándar 80g."),
                ("Rebanada pastel tres leches", "Repostería", 48.00, 24, "Bizcocho humectado con mezcla de tres leches y crema batida."),
                ("Rol de canela glaseado", "Pan dulce", 24.00, 30, "Espiral de canela con glaseado de vainilla."),
                ("Baguette masa madre", "Pan blanco", 32.00, 20, "Fermentación lenta de 18 horas."),
            ],
        )
    else:
        cur.execute(
            """
            UPDATE productos
            SET categoria = 'Producto estrella',
                especificaciones = CASE WHEN COALESCE(especificaciones, '') = '' THEN 'Producto estrella certificado para franquicias Dulce Agonía.' ELSE especificaciones END
            WHERE LOWER(nombre) LIKE '%cuerno%'
            """
        )

    # 5. Insumos
    if cur.execute("SELECT COUNT(*) FROM insumos").fetchone()[0] == 0:
        cur.executemany(
            "INSERT INTO insumos (nombre, unidad_medida, stock_actual, stock_minimo, stock_maximo, costo_unitario) VALUES (?, ?, ?, ?, ?, ?)",
            [
                ("Harina de trigo", "kg", 148.0, 30.0, 200.0, 14.50),
                ("Mantequilla", "kg", 42.0, 15.0, 65.0, 95.00),
                ("Chocolate", "kg", 18.0, 10.0, 35.0, 140.00),
                ("Higo", "kg", 8.0, 8.0, 24.0, 110.00),
                ("Levadura", "kg", 11.0, 4.0, 14.0, 45.00),
                ("Azúcar estándar", "kg", 65.0, 20.0, 100.0, 22.00),
                ("Huevo", "kg", 35.0, 15.0, 50.0, 38.00),
                ("Leche entera", "litros", 40.0, 15.0, 60.0, 24.00),
            ],
        )

    # 6. Empleados
    if cur.execute("SELECT COUNT(*) FROM empleados").fetchone()[0] == 0:
        cur.executemany(
            "INSERT INTO empleados (nombre, puesto, area, sucursal_id, salario_quincenal, tarifa_hora_extra, estado) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                ("Lucía Torres", "Encargada", "Centro-Oriente", 1, 7800.0, 130.0, "Activo"),
                ("Mario Reyes", "Cajero / Vendedor", "Las Palmas", 2, 5600.0, 110.0, "Activo"),
                ("Elena Cruz", "Gerente de producción", "Producción", None, 8400.0, 130.0, "Activo"),
                ("Jorge Lara", "Repostero", "Producción", None, 8200.0, 130.0, "Activo"),
                ("Rosa Méndez", "Cajera", "San Miguel", 3, 5800.0, 110.0, "Activo"),
                ("Javier Soto", "Chofer / Repartidor", "Distribución", None, 6200.0, 120.0, "Activo"),
                ("Marta León", "Vendedora", "Las Palmas", 2, 5600.0, 110.0, "Activo"),
                ("Raúl Díaz", "Hornero", "Producción", None, 7900.0, 130.0, "Activo"),
                ("Pedro Morales", "Despachador", "Villa Verde", 4, 5500.0, 110.0, "Activo"),
                ("Carlos Gómez", "Cajero", "Centro-Oriente", 1, 5600.0, 110.0, "Activo"),
            ],
        )

    # 7. Usuarios oficiales (RF14)
    cuentas_oficiales = [
        ("Ana Martínez", "ana@dulceagonia.mx", generate_password_hash("Admin123!"), "Propietario", 1, None),
        ("Elena Cruz", "elena@dulceagonia.mx", generate_password_hash("Pan123!"), "Gerente de producción", None, 3),
        ("Lucía Torres", "lucia@dulceagonia.mx", generate_password_hash("Caja123!"), "Encargado de sucursal", 1, 1),
        ("Carlos Gómez", "carlos@dulceagonia.mx", generate_password_hash("Caja123!"), "Cajero", 1, 10),
        ("Administración y RH", "rh@dulceagonia.mx", generate_password_hash("Rh123!"), "Administración/RH", None, None),
    ]
    for nombre, email, pwhash, rol, sucursal_id, emp_id in cuentas_oficiales:
        existe = cur.execute("SELECT id FROM usuarios WHERE LOWER(email) = ?", (email.lower(),)).fetchone()
        if existe:
            cur.execute(
                "UPDATE usuarios SET nombre = ?, password_hash = ?, rol = ?, sucursal_id = ?, empleado_id = ? WHERE id = ?",
                (nombre, pwhash, rol, sucursal_id, emp_id, existe["id"]),
            )
        else:
            cur.execute(
                "INSERT INTO usuarios (nombre, email, password_hash, rol, sucursal_id, empleado_id) VALUES (?, ?, ?, ?, ?, ?)",
                (nombre, email, pwhash, rol, sucursal_id, emp_id),
            )

    cur.execute("UPDATE ventas SET empleado_id = 10 WHERE empleado_id IS NULL")

    # 8. Recetas y sincronización de costo_lote real
    if cur.execute("SELECT COUNT(*) FROM recetas").fetchone()[0] == 0:
        cur.executemany(
            "INSERT INTO recetas (id, producto_id, nombre, categoria, rendimiento_piezas, costo_lote, estado, especificaciones) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (1, 1, "Cuerno relleno de higo", "Producto estrella", 24, 110.00, "Activa", "Especificación oficial franquicia: horneado 185°C · 18 min · brillo de huevo."),
                (2, 2, "Cuerno de chocolate", "Producto estrella", 24, 111.00, "Activa", "Especificación oficial franquicia: barra de chocolate semiamargo 60% cacao."),
                (3, 3, "Concha tradicional", "Pan dulce", 30, 66.10, "Activa", "Fermentación 45 min, pasta de vainilla/chocolate."),
                (4, 4, "Bolillo artesanal", "Pan blanco", 40, 35.50, "Activa", "Horno con vapor a 210°C · 16 min."),
                (5, 6, "Rebanada pastel tres leches", "Repostería", 12, 84.00, "Activa", "Refrigeración a 4°C mínimo 6 horas."),
            ],
        )
        cur.executemany(
            "INSERT INTO receta_ingredientes (receta_id, insumo_id, cantidad) VALUES (?, ?, ?)",
            [
                (1, 1, 1.6), (1, 2, 0.45), (1, 4, 0.35), (1, 5, 0.05), (1, 6, 0.15),
                (2, 1, 1.5), (2, 2, 0.40), (2, 3, 0.35), (2, 5, 0.05),
                (3, 1, 1.8), (3, 2, 0.30), (3, 6, 0.40), (3, 5, 0.06),
                (4, 1, 2.2), (4, 5, 0.08),
                (5, 1, 0.8), (5, 6, 0.6), (5, 7, 0.8), (5, 8, 1.2),
            ],
        )

    # Sincronizar costo_lote de todas las recetas con ingredientes para evitar discrepancias
    for r in cur.execute("SELECT id FROM recetas").fetchall():
        recalcular_costo_receta(cur, r["id"])

    # 9. Órdenes de producción y distribuciones iniciales (RF06, RN10)
    if cur.execute("SELECT COUNT(*) FROM ordenes_produccion").fetchone()[0] == 0:
        cur.executemany(
            "INSERT INTO ordenes_produccion (receta_id, lotes, piezas_producidas, costo_total) VALUES (?, ?, ?, ?)",
            [
                (1, 2, 48, 219.90),
                (2, 2, 48, 222.00),
                (3, 3, 90, 198.30),
            ],
        )

    if cur.execute("SELECT COUNT(*) FROM distribuciones_sucursal").fetchone()[0] == 0:
        cur.executemany(
            "INSERT INTO distribuciones_sucursal (orden_produccion_id, sucursal_id, producto_id, piezas, ruta, estado) VALUES (?, ?, ?, ?, ?, ?)",
            [
                (1, 1, 1, 24, "Ruta 1 · Centro", "Entregada"),
                (1, 2, 1, 24, "Planta Matriz", "Entregada"),
                (2, 3, 2, 24, "Ruta 2 · Sur-Oriente", "En ruta"),
                (3, 4, 3, 30, "Ruta 3 · Norte-Oriente", "Programada"),
            ],
        )

    # 10. Ventas semilla
    if cur.execute("SELECT COUNT(*) FROM ventas").fetchone()[0] == 0:
        cur.executemany(
            "INSERT INTO ventas (id, sucursal_id, empleado_id, metodo_pago, total, piezas_totales, creado_en) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (1, 1, 10, "Efectivo", 184.00, 10, "2026-11-28 09:15:00"),
                (2, 1, 10, "Tarjeta", 313.50, 17, "2026-11-28 10:30:00"),
                (3, 2, 2, "Efectivo", 96.00, 6, "2026-11-28 11:20:00"),
                (4, 1, 10, "Transferencia", 142.50, 12, "2026-11-28 12:10:00"),
                (5, 3, 5, "Efectivo", 130.00, 8, "2026-11-29 09:40:00"),
                (6, 4, 9, "Efectivo", 84.00, 6, "2026-11-29 10:15:00"),
                (7, 1, 10, "Efectivo", 56.00, 2, "2026-11-29 11:05:00"),
            ],
        )
        cur.executemany(
            "INSERT INTO detalle_ventas (venta_id, producto_id, cantidad, precio_unitario) VALUES (?, ?, ?, ?)",
            [
                (1, 1, 2, 28.00), (1, 3, 8, 16.00),
                (2, 2, 6, 26.00), (2, 1, 4, 28.00), (2, 4, 7, 6.50),
                (3, 3, 6, 16.00),
                (4, 1, 3, 28.00), (4, 4, 9, 6.50),
                (5, 2, 4, 26.00), (5, 4, 4, 6.50),
                (6, 1, 2, 28.00), (6, 5, 4, 7.00),
                (7, 1, 2, 28.00),
            ],
        )

    # 11. Cortes de caja semilla
    if cur.execute("SELECT COUNT(*) FROM cortes_caja").fetchone()[0] == 0:
        cur.executemany(
            "INSERT INTO cortes_caja (sucursal_id, empleado_id, fondo_inicial, efectivo_esperado, efectivo_contado, diferencia, requiere_investigacion) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (1, 1, 1500.00, 1740.00, 1740.00, 0.00, 0),
                (2, 1, 1500.00, 1596.00, 1596.00, 0.00, 0),
            ],
        )

    # 12. Asistencias semilla
    if cur.execute("SELECT COUNT(*) FROM asistencias").fetchone()[0] == 0:
        cur.executemany(
            "INSERT INTO asistencias (empleado_id, hora_entrada, estado) VALUES (?, ?, ?)",
            [
                (1, "08:01", "Presente"),
                (2, "08:12", "Retardo"),
                (3, "05:58", "Presente"),
                (4, "—", "Ausente"),
                (5, "07:55", "Presente"),
                (6, "07:30", "Presente"),
                (7, "08:00", "Presente"),
                (8, "06:05", "Presente"),
                (9, "07:45", "Presente"),
                (10, "08:00", "Presente"),
            ],
        )

    # 13. Solicitudes de horas extra semilla
    if cur.execute("SELECT COUNT(*) FROM solicitudes_horas_extra").fetchone()[0] == 0:
        cur.executemany(
            "INSERT INTO solicitudes_horas_extra (empleado_id, horas, monto, motivo, estado) VALUES (?, ?, ?, ?, ?)",
            [
                (3, 4.0, 520.0, "Horneado especial de roscas y piezas gourmet", "Pendiente"),
                (6, 3.5, 420.0, "Ruta adicional a sucursal Las Palmas", "Pendiente"),
                (7, 3.0, 360.0, "Cierre de inventario y mostrador en fin de semana", "Pendiente"),
                (8, 2.0, 260.0, "Mantenimiento preventivo y limpieza de hornos", "Pendiente"),
            ],
        )

    conn.commit()
    conn.close()


def get_sucursales_list(conn):
    rows = conn.execute(
        """
        SELECT s.*, f.franquiciatario, f.estado AS franquicia_estado
        FROM sucursales s
        LEFT JOIN franquicias f ON f.id = s.franquicia_id
        ORDER BY s.id
        """
    ).fetchall()
    return [
        {
            "id": r["id"],
            "nombre": r["nombre"],
            "direccion": r["direccion"],
            "piezas": int(r["piezas_semana"] or 0),
            "ventas": float(r["ventas_semana"] or 0.0),
            "crecimiento": float(r["crecimiento"] or 0.0),
            "meta": int(r["meta_porcentaje"] or 0),
            "latitud": r["latitud"],
            "longitud": r["longitud"],
            "distancia_planta_km": float(r["distancia_planta_km"] or 0.0),
            "ruta_distribucion": r["ruta_distribucion"] or "Ruta Oriente",
            "franquicia_id": r["franquicia_id"],
            "franquiciatario": r["franquiciatario"],
            "franquicia_estado": r["franquicia_estado"],
            "estado": r["estado"] or ("Proyectada" if "proyectada" in r["nombre"].lower() else "Activa"),
        }
        for r in rows
    ]


# ==================== AUTENTICACIÓN ====================

@app.route("/")
def index():
    if "user_id" in session:
        rol = canonical_role(session.get("rol") or session.get("user_role"))
        if rol == "Gerente de producción":
            return redirect(url_for("produccion"))
        elif rol == "Cajero":
            return redirect(url_for("ventas_pos"))
        return redirect(url_for("resumen"))
    return redirect(url_for("login"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        if "user_id" in session:
            return redirect(url_for("index"))
        return render_template("login.html")

    email = request.form.get("email", "").strip().lower()
    password = request.form.get("password", "")

    conn = get_db()
    user = conn.execute("SELECT * FROM usuarios WHERE LOWER(email) = ?", (email,)).fetchone()
    conn.close()

    if not user or not check_password_hash(user["password_hash"], password):
        return (
            render_template(
                "login.html",
                error="Correo electrónico o contraseña incorrectos.",
                email=email,
            ),
            401,
        )

    rol_canon = canonical_role(user["rol"])
    session["user_id"] = user["id"]
    session["user_name"] = user["nombre"]
    session["user_email"] = user["email"]
    session["rol"] = rol_canon
    session["user_role"] = rol_canon
    session["sucursal_id"] = user["sucursal_id"] or 1
    session["empleado_id"] = user["empleado_id"] if ("empleado_id" in user.keys() and user["empleado_id"]) else None

    partes = user["nombre"].split()
    initials = (partes[0][0] + (partes[1][0] if len(partes) > 1 else "")).upper()
    session["user_initials"] = initials

    role_labels = {
        "Propietario": "Propietario / Director General",
        "Gerente de producción": "Gerente de Producción",
        "Encargado de sucursal": "Encargado(a) de Sucursal",
        "Cajero": "Cajero(a) Mostrador",
        "Administración/RH": "Administración y RH",
    }
    session["user_role_label"] = role_labels.get(rol_canon, rol_canon)

    next_url = request.args.get("next")
    if next_url and next_url.startswith("/"):
        return redirect(next_url)

    if rol_canon == "Gerente de producción":
        return redirect(url_for("produccion"))
    elif rol_canon == "Cajero":
        return redirect(url_for("ventas_pos"))

    return redirect(url_for("resumen"))


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


# ==================== RESUMEN (RF02) ====================

@app.route("/resumen")
@login_required
@role_required("Propietario", "Gerente de producción", "Encargado de sucursal", "Administración/RH")
def resumen():
    sucursal_filtro = request.args.get("sucursal_id", type=int)
    periodo_filtro = request.args.get("periodo", "semana")

    conn = get_db()
    todas_sucursales = get_sucursales_list(conn)
    sucursales_filtradas = (
        [s for s in todas_sucursales if s["id"] == sucursal_filtro]
        if sucursal_filtro
        else todas_sucursales
    )
    sucursales_activas = [s for s in todas_sucursales if s["estado"] != "Proyectada"]
    sucursales_proyectadas = [s for s in todas_sucursales if s["estado"] == "Proyectada"]

    # Ventas y piezas reales + acumuladas de sucursales
    factor_periodo = 4 if periodo_filtro == "mes" else 1
    ventas_suc = sum(s["ventas"] for s in sucursales_filtradas if s["estado"] != "Proyectada") * factor_periodo
    piezas_suc = sum(s["piezas"] for s in sucursales_filtradas if s["estado"] != "Proyectada") * factor_periodo

    where_v = "WHERE v.sucursal_id = ?" if sucursal_filtro else ""
    params_v = (sucursal_filtro,) if sucursal_filtro else ()

    # Desglose por tipo de producto (RF01 / RF02) desde detalle_ventas
    por_cat = conn.execute(
        f"""
        SELECT p.categoria, COALESCE(SUM(dv.cantidad), 0) AS piezas, COALESCE(SUM(dv.cantidad * dv.precio_unitario), 0) AS monto
        FROM detalle_ventas dv
        JOIN ventas v ON v.id = dv.venta_id
        JOIN productos p ON p.id = dv.producto_id
        {where_v}
        GROUP BY p.categoria
        """,
        params_v,
    ).fetchall()
    cat_map = {r["categoria"]: {"piezas": int(r["piezas"]), "monto": float(r["monto"])} for r in por_cat}

    cuernos_piezas = cat_map.get("Producto estrella", {}).get("piezas", 0)
    pan_dulce_piezas = cat_map.get("Pan dulce", {}).get("piezas", 0) + cuernos_piezas
    pan_blanco_piezas = cat_map.get("Pan blanco", {}).get("piezas", 0)

    # Empleados y asistencia real de hoy (conectado a BD)
    total_empleados = conn.execute("SELECT COUNT(*) FROM empleados WHERE estado = 'Activo'").fetchone()[0]
    asis_rows = conn.execute(
        """
        SELECT COALESCE(a.estado, 'Sin registro') AS estado, COUNT(*) AS cnt
        FROM empleados e
        LEFT JOIN asistencias a ON a.empleado_id = e.id AND a.fecha = DATE('now', 'localtime')
        WHERE e.estado = 'Activo'
        GROUP BY COALESCE(a.estado, 'Sin registro')
        """
    ).fetchall()
    asis_map = {r["estado"]: r["cnt"] for r in asis_rows}
    presentes = asis_map.get("Presente", 0)
    retardos = asis_map.get("Retardo", 0)
    ausentes = asis_map.get("Ausente", 0) + asis_map.get("Sin registro", 0)
    pct_asis = round(((presentes + retardos) / total_empleados * 100)) if total_empleados else 0

    he_total = conn.execute(
        "SELECT COALESCE(SUM(horas), 0) FROM solicitudes_horas_extra WHERE estado IN ('Aprobada', 'Pendiente')"
    ).fetchone()[0]

    # Distribución por día para gráfica (calculada a partir de piezas totales)
    pesos = [0.12, 0.13, 0.135, 0.14, 0.155, 0.17, 0.15]
    base_dulce = max(pan_dulce_piezas, int(piezas_suc * 0.72))
    base_blanco = max(pan_blanco_piezas, int(piezas_suc * 0.28))
    chart_dulce = [round(base_dulce * w) for w in pesos]
    chart_blanco = [round(base_blanco * w) for w in pesos]

    conn.close()

    kpis = {
        "ventas_totales": round(ventas_suc, 2),
        "piezas_vendidas": int(piezas_suc),
        "sucursales_activas": len(sucursales_activas),
        "sucursales_totales": len(todas_sucursales),
        "sucursales_proyectadas": len(sucursales_proyectadas),
        "colaboradores": total_empleados,
        "cuernos_piezas": cuernos_piezas + (int(piezas_suc * 0.16) if piezas_suc else 0),
        "pan_dulce_piezas": base_dulce,
        "pan_blanco_piezas": base_blanco,
        "presentes": presentes,
        "retardos": retardos,
        "ausentes": ausentes,
        "pct_asistencia": pct_asis,
        "horas_extra": round(float(he_total), 1),
        "chart_dulce": chart_dulce,
        "chart_blanco": chart_blanco,
    }

    return render_template(
        "resumen.html",
        kpis=kpis,
        sucursales=sucursales_filtradas,
        todas_sucursales=todas_sucursales,
        sucursal_filtro=sucursal_filtro,
        periodo_filtro=periodo_filtro,
    )


# ==================== PUNTO DE VENTA Y CORTE DE CAJA (RF01, RN02, RN03, RNF08) ====================

@app.route("/ventas")
@login_required
@role_required("Propietario", "Encargado de sucursal", "Cajero")
def ventas_pos():
    rol_actual = canonical_role(session.get("rol"))
    default_suc = session.get("sucursal_id") or 1
    sucursal_id = request.args.get("sucursal_id", default_suc, type=int)

    conn = get_db()
    sucursales = conn.execute("SELECT id, nombre, estado FROM sucursales ORDER BY id").fetchall()
    cajeros = conn.execute(
        "SELECT id, nombre, puesto, area FROM empleados WHERE estado = 'Activo' ORDER BY nombre"
    ).fetchall()
    productos = conn.execute("SELECT * FROM productos ORDER BY categoria, nombre").fetchall()

    ultimo_corte = conn.execute(
        """
        SELECT c.id, c.creado_en, c.fondo_inicial, c.diferencia, c.requiere_investigacion,
               COALESCE(e.nombre, 'Encargado') AS responsable
        FROM cortes_caja c
        LEFT JOIN empleados e ON e.id = c.empleado_id
        WHERE c.sucursal_id = ?
        ORDER BY c.id DESC LIMIT 1
        """,
        (sucursal_id,),
    ).fetchone()

    if ultimo_corte:
        fondo_caja = float(ultimo_corte["fondo_inicial"])
    else:
        fondo_caja = 1500.00
    condicion_turno = "v.sucursal_id = ? AND v.corte_id IS NULL"
    params_turno = (sucursal_id,)

    ventas_rows = conn.execute(
        """
        SELECT v.id, strftime('%d/%m %H:%M', datetime(v.creado_en, 'localtime')) AS hora,
               s.nombre AS sucursal, v.metodo_pago, v.piezas_totales AS piezas, v.total,
               v.corte_id, v.nota_correccion,
               COALESCE(e.nombre, 'Cajero general') AS cajero
        FROM ventas v
        JOIN sucursales s ON s.id = v.sucursal_id
        LEFT JOIN empleados e ON e.id = v.empleado_id
        WHERE v.sucursal_id = ?
        ORDER BY v.id DESC LIMIT 20
        """,
        (sucursal_id,),
    ).fetchall()

    cortes_recientes = conn.execute(
        """
        SELECT c.id, strftime('%d/%m %H:%M', datetime(c.creado_en, 'localtime')) AS fecha,
               c.efectivo_esperado, c.efectivo_contado, c.diferencia, c.requiere_investigacion,
               COALESCE(e.nombre, 'Encargado') AS responsable
        FROM cortes_caja c
        LEFT JOIN empleados e ON e.id = c.empleado_id
        WHERE c.sucursal_id = ?
        ORDER BY c.id DESC LIMIT 5
        """,
        (sucursal_id,),
    ).fetchall()

    efectivo = conn.execute(
        f"SELECT COALESCE(SUM(total), 0) FROM ventas v WHERE {condicion_turno} AND v.metodo_pago = 'Efectivo'",
        params_turno,
    ).fetchone()[0]
    tarjeta = conn.execute(
        f"SELECT COALESCE(SUM(total), 0) FROM ventas v WHERE {condicion_turno} AND v.metodo_pago != 'Efectivo'",
        params_turno,
    ).fetchone()[0]
    tickets = conn.execute(
        f"SELECT COUNT(*) FROM ventas v WHERE {condicion_turno}",
        params_turno,
    ).fetchone()[0]

    conn.close()

    total_ventas = float(efectivo + tarjeta)
    turno = {
        "sucursal_id": sucursal_id,
        "total_ventas": total_ventas,
        "efectivo_caja": fondo_caja + float(efectivo),
        "tarjeta_caja": float(tarjeta),
        "num_tickets": tickets,
        "ticket_promedio": (total_ventas / tickets) if tickets else 0.0,
        "fondo_inicial": fondo_caja,
    }
    return render_template(
        "ventas_pos.html",
        sucursales=sucursales,
        sucursal_id=sucursal_id,
        cajeros=cajeros,
        productos=productos,
        ventas_recientes=ventas_rows,
        cortes_recientes=cortes_recientes,
        turno=turno,
        puede_corte=rol_actual in ("Encargado de sucursal", "Propietario"),
        puede_corregir_venta=rol_actual in ("Encargado de sucursal", "Propietario"),
    )


@app.route("/api/ventas", methods=["POST"])
@login_required
@role_required("Propietario", "Encargado de sucursal", "Cajero")
def api_registrar_venta():
    data = request.get_json()
    if not data:
        return jsonify({"error": "Petición inválida o cuerpo vacío"}), 400

    items = data.get("items", [])
    if not items:
        return jsonify({"error": "El carrito está vacío"}), 400

    sucursal_id = data.get("sucursal_id") or session.get("sucursal_id")
    metodo_pago = data.get("metodo_pago", "Efectivo")
    id_empleado = data.get("id_empleado") or data.get("empleado_id") or session.get("empleado_id")
    if id_empleado:
        try:
            id_empleado = int(id_empleado)
        except (ValueError, TypeError):
            id_empleado = None

    if not sucursal_id:
        return jsonify({"error": "Sucursal no especificada (RN02)"}), 400

    conn = get_db()
    cur = conn.cursor()
    try:
        sucursal = cur.execute("SELECT id, nombre FROM sucursales WHERE id = ?", (sucursal_id,)).fetchone()
        if not sucursal:
            conn.close()
            return jsonify({"error": "Sucursal no válida"}), 404

        if not id_empleado:
            emp_fallback = cur.execute("SELECT id FROM empleados WHERE estado = 'Activo' ORDER BY id LIMIT 1").fetchone()
            id_empleado = emp_fallback["id"] if emp_fallback else None

        total_calculado = 0.0
        piezas_totales = 0
        items_procesados = []

        for item in items:
            prod_id = item.get("id")
            cant = int(item.get("cantidad", 0))
            if cant <= 0:
                conn.close()
                return jsonify({"error": f"Cantidad no válida para producto ID {prod_id}"}), 400

            prod = cur.execute("SELECT id, nombre, precio, stock FROM productos WHERE id = ?", (prod_id,)).fetchone()
            if not prod:
                conn.close()
                return jsonify({"error": f"El producto con ID {prod_id} no existe"}), 404
            if prod["stock"] < cant:
                conn.close()
                return jsonify({
                    "error": f"Stock insuficiente para '{prod['nombre']}'. Disponible: {prod['stock']}, Solicitado: {cant}"
                }), 400

            precio_unitario = float(prod["precio"])
            total_calculado += precio_unitario * cant
            piezas_totales += cant
            items_procesados.append({"id": prod["id"], "precio": precio_unitario, "cantidad": cant})

        cur.execute(
            "INSERT INTO ventas (sucursal_id, empleado_id, metodo_pago, total, piezas_totales) VALUES (?, ?, ?, ?, ?)",
            (sucursal_id, id_empleado, metodo_pago, round(total_calculado, 2), piezas_totales),
        )
        venta_id = cur.lastrowid

        for item in items_procesados:
            cur.execute(
                "INSERT INTO detalle_ventas (venta_id, producto_id, cantidad, precio_unitario) VALUES (?, ?, ?, ?)",
                (venta_id, item["id"], item["cantidad"], item["precio"]),
            )
            cur.execute("UPDATE productos SET stock = stock - ? WHERE id = ?", (item["cantidad"], item["id"]))

        # Mantener métricas de la sucursal sincronizadas
        cur.execute(
            "UPDATE sucursales SET piezas_semana = COALESCE(piezas_semana, 0) + ?, ventas_semana = COALESCE(ventas_semana, 0) + ? WHERE id = ?",
            (piezas_totales, round(total_calculado, 2), sucursal_id),
        )

        conn.commit()
        conn.close()
        return jsonify({
            "ok": True,
            "venta_id": venta_id,
            "total": round(total_calculado, 2),
            "piezas": piezas_totales,
        })
    except Exception as e:
        conn.rollback()
        conn.close()
        return jsonify({"error": f"Error al procesar la venta: {str(e)}"}), 500


@app.route("/api/ventas/<int:venta_id>", methods=["PUT"])
@login_required
@role_required("Propietario", "Encargado de sucursal")
def api_corregir_venta(venta_id):
    """RNF08: Corrección de venta cerrada únicamente por gerente/propietario con motivo auditado."""
    data = request.get_json() or {}
    nuevo_total = data.get("total")
    nuevo_metodo = data.get("metodo_pago")
    motivo = (data.get("motivo") or "").strip()

    if not motivo:
        return jsonify({"error": "Debes especificar el motivo de la corrección gerencial (RNF08)."}), 400

    conn = get_db()
    cur = conn.cursor()
    venta = cur.execute("SELECT * FROM ventas WHERE id = ?", (venta_id,)).fetchone()
    if not venta:
        conn.close()
        return jsonify({"error": "Venta no encontrada"}), 404

    total_final = float(nuevo_total) if nuevo_total not in (None, "") else float(venta["total"])
    if total_final < 0:
        conn.close()
        return jsonify({"error": "El total corregido no puede ser negativo"}), 400
    metodo_final = nuevo_metodo or venta["metodo_pago"]
    nota = f"Corregida por {session.get('user_name')} ({session.get('rol')}): {motivo}"

    diff = total_final - float(venta["total"])
    cur.execute(
        "UPDATE ventas SET total = ?, metodo_pago = ?, nota_correccion = ? WHERE id = ?",
        (round(total_final, 2), metodo_final, nota, venta_id),
    )
    if abs(diff) > 0.001:
        cur.execute(
            "UPDATE sucursales SET ventas_semana = MAX(0, COALESCE(ventas_semana, 0) + ?) WHERE id = ?",
            (round(diff, 2), venta["sucursal_id"]),
        )
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "venta_id": venta_id, "total": round(total_final, 2), "nota": nota})


@app.route("/api/corte-caja", methods=["POST"])
@login_required
@role_required("Encargado de sucursal", "Propietario")
def api_corte_caja():
    """RN03 & RNF08: Corte de caja realizado por Encargado de sucursal; cierra/bloquea ventas del turno y marca investigación si hay diferencia."""
    data = request.get_json()
    if not data or "efectivo_contado" not in data or "sucursal_id" not in data:
        return jsonify({"error": "Datos incompletos para el corte de caja"}), 400

    try:
        contado = float(data["efectivo_contado"])
        sucursal_id = int(data["sucursal_id"])
    except (ValueError, TypeError):
        return jsonify({"error": "Formato numérico no válido"}), 400

    empleado_id = session.get("empleado_id")
    conn = get_db()
    cur = conn.cursor()
    try:
        ultimo_corte = cur.execute(
            "SELECT creado_en, fondo_inicial FROM cortes_caja WHERE sucursal_id = ? ORDER BY id DESC LIMIT 1",
            (sucursal_id,),
        ).fetchone()

        fondo_inicial = float(ultimo_corte["fondo_inicial"]) if ultimo_corte else 1500.00
        efectivo_ventas = cur.execute(
            """
            SELECT COALESCE(SUM(total), 0) FROM ventas
            WHERE sucursal_id = ? AND corte_id IS NULL AND metodo_pago = 'Efectivo'
            """,
            (sucursal_id,),
        ).fetchone()[0]

        esperado = round(fondo_inicial + float(efectivo_ventas), 2)
        diferencia = round(contado - esperado, 2)
        requiere_inv = 1 if abs(diferencia) > 0.009 else 0

        cur.execute(
            """
            INSERT INTO cortes_caja (sucursal_id, empleado_id, fondo_inicial, efectivo_esperado, efectivo_contado, diferencia, requiere_investigacion)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (sucursal_id, empleado_id, fondo_inicial, esperado, round(contado, 2), diferencia, requiere_inv),
        )
        corte_id = cur.lastrowid

        # RNF08: Bloquear todas las ventas abiertas de esta sucursal asociándolas al corte
        cur.execute(
            "UPDATE ventas SET corte_id = ? WHERE sucursal_id = ? AND corte_id IS NULL",
            (corte_id, sucursal_id),
        )

        conn.commit()
        conn.close()
        return jsonify({
            "ok": True,
            "corte_id": corte_id,
            "esperado": esperado,
            "contado": round(contado, 2),
            "diferencia": diferencia,
            "requiere_investigacion": bool(requiere_inv),
        })
    except Exception as e:
        conn.rollback()
        conn.close()
        return jsonify({"error": f"Error al registrar corte de caja: {str(e)}"}), 500


# ==================== SUCURSALES, MARCA Y FRANQUICIAS (RF11, RF12, RN09, RN10) ====================

@app.route("/sucursales")
@login_required
@role_required("Propietario", "Encargado de sucursal", "Administración/RH")
def sucursales():
    rol_actual = canonical_role(session.get("rol"))
    conn = get_db()
    data = get_sucursales_list(conn)
    marca = conn.execute("SELECT * FROM registro_marca ORDER BY id LIMIT 1").fetchone()
    franquicias_rows = conn.execute(
        """
        SELECT f.*, COUNT(s.id) AS num_sucursales
        FROM franquicias f
        LEFT JOIN sucursales s ON s.franquicia_id = f.id
        GROUP BY f.id
        ORDER BY f.id DESC
        """
    ).fetchall()
    conn.close()

    activas = [s for s in data if s["estado"] != "Proyectada"]
    proyectadas = [s for s in data if s["estado"] == "Proyectada"]

    return render_template(
        "sucursales.html",
        sucursales=data,
        num_activas=len(activas),
        num_proyectadas=len(proyectadas),
        marca=dict(marca) if marca else None,
        franquicias=[dict(f) for f in franquicias_rows],
        puede_gestionar_sucursales=(rol_actual == "Propietario"),
    )


@app.route("/api/sucursales", methods=["POST"])
@login_required
@role_required("Propietario")
def api_crear_sucursal():
    data = request.get_json()
    if not data or not data.get("nombre") or not data.get("direccion"):
        return jsonify({"error": "Nombre y dirección son obligatorios"}), 400

    nombre = data["nombre"].strip()
    direccion = data["direccion"].strip()
    piezas = int(data.get("piezas_semana", 0))
    ventas = float(data.get("ventas_semana", 0.0))
    crecimiento = float(data.get("crecimiento", 5.0))
    meta = int(data.get("meta_porcentaje", 80))
    distancia = float(data.get("distancia_planta_km", 10.0))
    ruta = (data.get("ruta_distribucion") or "Ruta de distribución asignada desde planta").strip()
    estado = data.get("estado", "Activa")
    franquicia_id = data.get("franquicia_id") or None
    if franquicia_id in ("", "null", None):
        franquicia_id = None
    else:
        franquicia_id = int(franquicia_id)

    try:
        latitud = float(data["latitud"]) if data.get("latitud") not in (None, "") else 19.4326
        longitud = float(data["longitud"]) if data.get("longitud") not in (None, "") else -99.1332
    except (TypeError, ValueError):
        return jsonify({"error": "Coordenadas de latitud/longitud inválidas"}), 400

    conn = get_db()
    cur = conn.cursor()

    # RN09: Si se asigna a franquicia, validar que esté vigente y firmada
    if franquicia_id:
        frq = cur.execute("SELECT * FROM franquicias WHERE id = ?", (franquicia_id,)).fetchone()
        if not frq or frq["estado"] != "Vigente" or not frq["firmado_propietario"]:
            conn.close()
            return jsonify({"error": "RN09: Solo se puede asignar una sucursal a una franquicia con contrato vigente firmado por el propietario."}), 400

    cur.execute(
        """
        INSERT INTO sucursales (nombre, direccion, piezas_semana, ventas_semana, crecimiento, meta_porcentaje, latitud, longitud, distancia_planta_km, ruta_distribucion, franquicia_id, estado)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (nombre, direccion, piezas, ventas, crecimiento, meta, latitud, longitud, distancia, ruta, franquicia_id, estado),
    )
    sucursal_id = cur.lastrowid
    conn.commit()
    conn.close()

    return jsonify({
        "ok": True,
        "sucursal_id": sucursal_id,
        "nombre": nombre,
        "latitud": latitud,
        "longitud": longitud,
        "distancia_planta_km": distancia,
        "ruta_distribucion": ruta,
    })


@app.route("/api/marca", methods=["POST"])
@login_required
@role_required("Propietario")
def api_actualizar_marca():
    """RF11: Registrar / actualizar el registro de la marca Dulce Agonía."""
    data = request.get_json() or {}
    nombre_marca = (data.get("nombre_marca") or "Dulce Agonía").strip()
    numero_registro = (data.get("numero_registro") or "").strip()
    estatus = data.get("estatus", "Registrada")
    especificacion = (data.get("especificacion_estrella") or "").strip()

    conn = get_db()
    cur = conn.cursor()
    existe = cur.execute("SELECT id FROM registro_marca ORDER BY id LIMIT 1").fetchone()
    if existe:
        cur.execute(
            """
            UPDATE registro_marca
            SET nombre_marca = ?, numero_registro = ?, estatus = ?, especificacion_estrella = ?, actualizado_en = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (nombre_marca, numero_registro, estatus, especificacion, existe["id"]),
        )
    else:
        cur.execute(
            "INSERT INTO registro_marca (nombre_marca, numero_registro, estatus, especificacion_estrella) VALUES (?, ?, ?, ?)",
            (nombre_marca, numero_registro, estatus, especificacion),
        )
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "mensaje": "Registro de marca actualizado correctamente."})


@app.route("/api/franquicias", methods=["POST"])
@login_required
@role_required("Propietario")
def api_crear_franquicia():
    """RF11 & RN09: Alta de franquicia validando marca registrada y contrato firmado para estado Vigente."""
    data = request.get_json() or {}
    franquiciatario = (data.get("franquiciatario") or "").strip()
    contrato = (data.get("contrato") or "").strip()
    estado = data.get("estado", "En trámite")
    firmado = 1 if data.get("firmado_propietario") else 0

    if not franquiciatario:
        return jsonify({"error": "El nombre del franquiciatario es obligatorio."}), 400

    conn = get_db()
    cur = conn.cursor()
    marca = cur.execute("SELECT estatus FROM registro_marca ORDER BY id LIMIT 1").fetchone()
    marca_ok = marca and marca["estatus"] == "Registrada"

    if estado == "Vigente":
        if not marca_ok:
            conn.close()
            return jsonify({"error": "RN09: No se puede otorgar una franquicia vigente sin marca registrada."}), 400
        if not contrato or not firmado:
            conn.close()
            return jsonify({"error": "RN09: Una franquicia vigente requiere número de contrato y firma del propietario."}), 400

    cur.execute(
        "INSERT INTO franquicias (franquiciatario, contrato, estado, firmado_propietario) VALUES (?, ?, ?, ?)",
        (franquiciatario, contrato, estado, firmado),
    )
    frq_id = cur.lastrowid
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "franquicia_id": frq_id, "mensaje": f"Franquicia para '{franquiciatario}' registrada ({estado})."})


@app.route("/api/franquicias/<int:frq_id>", methods=["PUT"])
@login_required
@role_required("Propietario")
def api_actualizar_franquicia(frq_id):
    data = request.get_json() or {}
    estado = data.get("estado")
    firmado = 1 if data.get("firmado_propietario") else 0
    contrato = (data.get("contrato") or "").strip()

    conn = get_db()
    cur = conn.cursor()
    frq = cur.execute("SELECT * FROM franquicias WHERE id = ?", (frq_id,)).fetchone()
    if not frq:
        conn.close()
        return jsonify({"error": "Franquicia no encontrada"}), 404

    marca = cur.execute("SELECT estatus FROM registro_marca ORDER BY id LIMIT 1").fetchone()
    marca_ok = marca and marca["estatus"] == "Registrada"
    contrato_final = contrato or frq["contrato"] or ""

    if estado == "Vigente":
        if not marca_ok or not contrato_final or not firmado:
            conn.close()
            return jsonify({"error": "RN09: Para activar una franquicia se requiere marca registrada, contrato y firma del propietario."}), 400

    cur.execute(
        "UPDATE franquicias SET estado = ?, contrato = ?, firmado_propietario = ? WHERE id = ?",
        (estado or frq["estado"], contrato_final, firmado, frq_id),
    )
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "mensaje": "Estado de franquicia actualizado."})


# ==================== REPORTES GERENCIALES (RF02, RF13) ====================

@app.route("/reportes")
@login_required
@role_required("Propietario", "Gerente de producción", "Encargado de sucursal", "Administración/RH")
def reportes():
    sucursal_id = request.args.get("sucursal_id", type=int)
    fecha_inicio = request.args.get("fecha_inicio", "").strip()
    fecha_fin = request.args.get("fecha_fin", "").strip()

    conn = get_db()
    todas_sucursales = get_sucursales_list(conn)
    sucursales_filtradas = [s for s in todas_sucursales if s["id"] == sucursal_id] if sucursal_id else todas_sucursales

    conds = []
    params = []
    if sucursal_id:
        conds.append("v.sucursal_id = ?")
        params.append(sucursal_id)
    if fecha_inicio:
        conds.append("DATE(v.creado_en, 'localtime') >= ?")
        params.append(fecha_inicio)
    if fecha_fin:
        conds.append("DATE(v.creado_en, 'localtime') <= ?")
        params.append(fecha_fin)
    where_v = ("WHERE " + " AND ".join(conds)) if conds else ""

    # 1. Ventas & Estadístico por tipo de producto (RF02, RF13)
    res_v = conn.execute(
        f"SELECT COALESCE(SUM(v.total), 0) AS total, COALESCE(SUM(v.piezas_totales), 0) AS piezas, COUNT(*) AS tickets FROM ventas v {where_v}",
        params,
    ).fetchone()
    total_ventas_bd = float(res_v["total"] or 0.0)
    piezas_bd = int(res_v["piezas"] or 0)
    tickets_bd = int(res_v["tickets"] or 0)
    ticket_promedio = (total_ventas_bd / tickets_bd) if tickets_bd else 0.0

    ventas_por_tipo = conn.execute(
        f"""
        SELECT p.categoria AS tipo, COALESCE(SUM(dv.cantidad), 0) AS piezas, COALESCE(SUM(dv.cantidad * dv.precio_unitario), 0) AS monto
        FROM detalle_ventas dv
        JOIN ventas v ON v.id = dv.venta_id
        JOIN productos p ON p.id = dv.producto_id
        {where_v}
        GROUP BY p.categoria
        ORDER BY piezas DESC
        """,
        params,
    ).fetchall()

    # 2. Producción
    conds_p = []
    params_p = []
    if fecha_inicio:
        conds_p.append("DATE(op.creado_en, 'localtime') >= ?")
        params_p.append(fecha_inicio)
    if fecha_fin:
        conds_p.append("DATE(op.creado_en, 'localtime') <= ?")
        params_p.append(fecha_fin)
    where_p = ("WHERE " + " AND ".join(conds_p)) if conds_p else ""

    res_p = conn.execute(
        f"SELECT COALESCE(SUM(piezas_producidas), 0) AS piezas, COALESCE(SUM(lotes), 0) AS lotes, COALESCE(SUM(costo_total), 0) AS costo FROM ordenes_produccion op {where_p}",
        params_p,
    ).fetchone()
    top_recetas = conn.execute(
        f"""
        SELECT r.nombre, COALESCE(SUM(op.lotes), 0) AS lotes, COALESCE(SUM(op.piezas_producidas), 0) AS piezas
        FROM recetas r
        LEFT JOIN ordenes_produccion op ON op.receta_id = r.id {"AND " + " AND ".join(conds_p) if conds_p else ""}
        GROUP BY r.id
        ORDER BY piezas DESC LIMIT 6
        """,
        params_p,
    ).fetchall()

    # 3. Inventario (RF13 - 4ta pestaña explícita)
    insumos_rows = conn.execute("SELECT * FROM insumos ORDER BY (stock_actual / stock_maximo) ASC").fetchall()
    insumos_rep = []
    valor_inventario = 0.0
    criticos_inv = 0
    for i in insumos_rows:
        val = float(i["stock_actual"]) * float(i["costo_unitario"] or 0.0)
        valor_inventario += val
        crit = i["stock_actual"] <= i["stock_minimo"]
        if crit:
            criticos_inv += 1
        insumos_rep.append({
            "nombre": i["nombre"],
            "unidad": i["unidad_medida"],
            "actual": round(i["stock_actual"], 1),
            "minimo": round(i["stock_minimo"], 1),
            "maximo": round(i["stock_maximo"], 1),
            "valor": round(val, 2),
            "critico": crit,
        })
    sol_pend = conn.execute("SELECT COUNT(*) FROM solicitudes_compra WHERE estado != 'Entregada'").fetchone()[0]

    # 4. Personal / Nómina
    where_emp = "WHERE e.estado = 'Activo'" + (" AND e.sucursal_id = ?" if sucursal_id else "")
    params_emp = (sucursal_id,) if sucursal_id else ()
    total_empleados = conn.execute(f"SELECT COUNT(*) FROM empleados e {where_emp}", params_emp).fetchone()[0]
    total_nomina_sem = conn.execute(
        f"SELECT COALESCE(SUM(e.salario_quincenal / 2.0), 0) FROM empleados e {where_emp}", params_emp
    ).fetchone()[0]
    horas_extra = conn.execute(
        "SELECT COALESCE(SUM(horas), 0), COALESCE(SUM(monto), 0) FROM solicitudes_horas_extra WHERE estado IN ('Aprobada', 'Pagada')"
    ).fetchone()
    nomina_areas = conn.execute(
        f"""
        SELECT e.area, SUM(e.salario_quincenal / 2.0) AS monto, COUNT(*) AS empleados
        FROM empleados e
        {where_emp}
        GROUP BY e.area
        """,
        params_emp,
    ).fetchall()

    conn.close()

    ventas_consolidado = sum(s["ventas"] for s in sucursales_filtradas if s["estado"] != "Proyectada")
    kpis_reporte = {
        "ventas": {
            "ingreso_total": round(ventas_consolidado if not (fecha_inicio or fecha_fin) else total_ventas_bd, 2),
            "ventas_pos_filtradas": round(total_ventas_bd, 2),
            "piezas_filtradas": piezas_bd,
            "tickets_filtrados": tickets_bd,
            "ticket_promedio": round(ticket_promedio, 2),
            "horas_extra": f"{float(horas_extra[0]):.1f} h",
            "por_tipo": [dict(r) for r in ventas_por_tipo],
        },
        "produccion": {
            "piezas_horneadas": int(res_p["piezas"] or 0),
            "lotes_totales": int(res_p["lotes"] or 0),
            "costo_materia_prima": round(float(res_p["costo"] or 0.0), 2),
            "eficiencia": "96.4%",
            "top_recetas": top_recetas,
        },
        "inventario": {
            "total_insumos": len(insumos_rep),
            "criticos": criticos_inv,
            "valor_total": round(valor_inventario, 2),
            "solicitudes_pendientes": sol_pend,
            "lista": insumos_rep,
        },
        "personal": {
            "total_colaboradores": total_empleados,
            "presupuesto_salarios": round(float(total_nomina_sem), 2),
            "horas_extra_monto": round(float(horas_extra[1]), 2),
            "asistencia_promedio": "92.5%",
            "nomina_areas": nomina_areas,
        },
    }

    return render_template(
        "reportes.html",
        sucursales=sucursales_filtradas,
        todas_sucursales=todas_sucursales,
        sucursal_filtro=sucursal_id,
        fecha_inicio=fecha_inicio,
        fecha_fin=fecha_fin,
        kpis=kpis_reporte,
    )


@app.route("/api/reportes/exportar")
@login_required
@role_required("Propietario", "Gerente de producción", "Encargado de sucursal", "Administración/RH")
def api_exportar_reporte():
    sucursal_id = request.args.get("sucursal_id", type=int)
    fecha_inicio = request.args.get("fecha_inicio", "").strip()
    fecha_fin = request.args.get("fecha_fin", "").strip()

    conn = get_db()
    output = io.StringIO()
    writer = csv.writer(output)

    writer.writerow(["=== REPORTE GERENCIAL - DULCE AGONIA ==="])
    writer.writerow(["Fecha de emision", datetime.now().strftime("%Y-%m-%d %H:%M:%S")])
    writer.writerow(["Filtro sucursal_id", sucursal_id or "Todas", "Desde", fecha_inicio or "Inicio", "Hasta", fecha_fin or "Hoy"])
    writer.writerow([])

    writer.writerow(["--- RED DE SUCURSALES ---"])
    writer.writerow(["ID", "Nombre", "Direccion", "Distancia Planta (km)", "Estado", "Ventas Semana ($)", "Piezas Semana", "Meta %"])
    q_suc = "SELECT * FROM sucursales" + (" WHERE id = ?" if sucursal_id else "")
    for s in conn.execute(q_suc, (sucursal_id,) if sucursal_id else ()).fetchall():
        writer.writerow([s["id"], s["nombre"], s["direccion"], s["distancia_planta_km"], s["estado"], s["ventas_semana"], s["piezas_semana"], f"{s['meta_porcentaje']}%"])
    writer.writerow([])

    conds = []
    params = []
    if sucursal_id:
        conds.append("v.sucursal_id = ?")
        params.append(sucursal_id)
    if fecha_inicio:
        conds.append("DATE(v.creado_en, 'localtime') >= ?")
        params.append(fecha_inicio)
    if fecha_fin:
        conds.append("DATE(v.creado_en, 'localtime') <= ?")
        params.append(fecha_fin)
    where_v = ("WHERE " + " AND ".join(conds)) if conds else ""

    writer.writerow(["--- HISTORIAL DE VENTAS ---"])
    writer.writerow(["Folio", "Fecha / Hora", "Sucursal", "Cajero", "Metodo de Pago", "Piezas", "Total ($)"])
    for v in conn.execute(
        f"""
        SELECT v.id, v.creado_en, s.nombre AS sucursal, COALESCE(e.nombre, 'N/A') AS cajero, v.metodo_pago, v.piezas_totales, v.total
        FROM ventas v
        JOIN sucursales s ON s.id = v.sucursal_id
        LEFT JOIN empleados e ON e.id = v.empleado_id
        {where_v}
        ORDER BY v.id DESC LIMIT 200
        """,
        params,
    ).fetchall():
        writer.writerow([v["id"], v["creado_en"], v["sucursal"], v["cajero"], v["metodo_pago"], v["piezas_totales"], v["total"]])
    writer.writerow([])

    writer.writerow(["--- ALMACEN E INSUMOS ---"])
    writer.writerow(["ID", "Insumo", "Unidad", "Stock Actual", "Stock Minimo", "Costo Unitario ($)"])
    for i in conn.execute("SELECT * FROM insumos").fetchall():
        writer.writerow([i["id"], i["nombre"], i["unidad_medida"], i["stock_actual"], i["stock_minimo"], i["costo_unitario"]])
    writer.writerow([])

    writer.writerow(["--- PLANTILLA DE PERSONAL Y SALARIO SEMANAL ---"])
    writer.writerow(["ID", "Nombre", "Puesto", "Area", "Salario Semanal ($)", "Tarifa Hora Extra ($)"])
    for e in conn.execute("SELECT * FROM empleados WHERE estado = 'Activo'").fetchall():
        writer.writerow([e["id"], e["nombre"], e["puesto"], e["area"], round(e["salario_quincenal"] / 2.0, 2), e["tarifa_hora_extra"]])

    conn.close()
    filename = f"reporte_dulce_agonia_{datetime.now().strftime('%Y%m%d_%H%M')}.csv"
    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


# ==================== PRODUCTOS Y RECETAS (RF10, RN08) ====================

@app.route("/recetas")
@login_required
@role_required("Propietario", "Gerente de producción")
def recetas():
    conn = get_db()
    rows = conn.execute(
        """
        SELECT r.id, r.nombre, r.categoria, r.rendimiento_piezas, r.costo_lote, r.estado,
               r.especificaciones, r.producto_id, p.nombre AS producto_vinculado,
               COUNT(ri.id) AS num_ingredientes
        FROM recetas r
        LEFT JOIN productos p ON p.id = r.producto_id
        LEFT JOIN receta_ingredientes ri ON ri.receta_id = r.id
        GROUP BY r.id
        ORDER BY r.id
        """
    ).fetchall()

    productos_rows = conn.execute("SELECT * FROM productos ORDER BY categoria, nombre").fetchall()
    insumos_rows = conn.execute("SELECT id, nombre, unidad_medida, costo_unitario FROM insumos ORDER BY nombre").fetchall()
    conn.close()

    lista = [
        {
            "id": r["id"],
            "nombre": r["nombre"],
            "categoria": r["categoria"],
            "rendimiento": f"{r['rendimiento_piezas']} piezas",
            "rendimiento_piezas": r["rendimiento_piezas"],
            "costo_lote": float(r["costo_lote"] or 0.0),
            "estado": r["estado"],
            "especificaciones": r["especificaciones"] or "",
            "producto_id": r["producto_id"],
            "producto_vinculado": r["producto_vinculado"],
            "num_ingredientes": r["num_ingredientes"],
        }
        for r in rows
    ]
    productos = [dict(p) for p in productos_rows]
    insumos = [
        {
            "id": i["id"],
            "nombre": i["nombre"],
            "unidad_medida": i["unidad_medida"],
            "costo_unitario": float(i["costo_unitario"] or 0.0),
        }
        for i in insumos_rows
    ]

    return render_template("recetas.html", recetas=lista, productos=productos, insumos=insumos)


@app.route("/api/productos", methods=["POST"])
@login_required
@role_required("Gerente de producción")
def api_crear_producto():
    """RF10 & RN08: Alta de producto en catálogo reservada al Gerente de producción."""
    data = request.get_json() or {}
    nombre = (data.get("nombre") or "").strip()
    categoria = (data.get("categoria") or "").strip()
    especificaciones = (data.get("especificaciones") or "").strip()
    if not nombre or not categoria:
        return jsonify({"error": "Nombre y categoría son obligatorios."}), 400
    try:
        precio = float(data.get("precio", 0))
        stock = int(data.get("stock", 0))
        if precio <= 0 or stock < 0:
            return jsonify({"error": "El precio debe ser mayor a 0 y el stock no negativo."}), 400
    except (ValueError, TypeError):
        return jsonify({"error": "Precio o stock no válidos."}), 400

    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO productos (nombre, categoria, precio, stock, especificaciones) VALUES (?, ?, ?, ?, ?)",
        (nombre, categoria, round(precio, 2), stock, especificaciones),
    )
    prod_id = cur.lastrowid
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "producto_id": prod_id, "nombre": nombre}), 201


@app.route("/api/productos/<int:prod_id>", methods=["PUT"])
@login_required
@role_required("Gerente de producción")
def api_actualizar_producto(prod_id):
    """RF10 & RN08: Edición de producto y especificaciones de producto estrella reservada al Gerente de producción."""
    data = request.get_json() or {}
    nombre = (data.get("nombre") or "").strip()
    categoria = (data.get("categoria") or "").strip()
    especificaciones = (data.get("especificaciones") or "").strip()
    if not nombre or not categoria:
        return jsonify({"error": "Nombre y categoría son obligatorios."}), 400
    try:
        precio = float(data.get("precio", 0))
        stock = int(data.get("stock", 0))
    except (ValueError, TypeError):
        return jsonify({"error": "Valores numéricos no válidos."}), 400

    conn = get_db()
    cur = conn.cursor()
    if not cur.execute("SELECT id FROM productos WHERE id = ?", (prod_id,)).fetchone():
        conn.close()
        return jsonify({"error": "Producto no encontrado"}), 404
    cur.execute(
        "UPDATE productos SET nombre = ?, categoria = ?, precio = ?, stock = ?, especificaciones = ? WHERE id = ?",
        (nombre, categoria, round(precio, 2), stock, especificaciones, prod_id),
    )
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "mensaje": "Producto actualizado correctamente."})


@app.route("/api/recetas", methods=["POST"])
@login_required
@role_required("Gerente de producción")
def api_crear_receta():
    data = request.get_json()
    if not data or not data.get("nombre") or not data.get("categoria"):
        return jsonify({"error": "Nombre y categoría son requeridos"}), 400

    nombre = data["nombre"].strip()
    categoria = data["categoria"].strip()
    rendimiento = int(data.get("rendimiento_piezas", 24))
    costo_lote = float(data.get("costo_lote", 0.0))
    estado = data.get("estado", "Activa")
    especificaciones = (data.get("especificaciones") or "").strip()
    producto_id = data.get("producto_id") or None
    producto_id = None if producto_id in ("", "null", None) else int(producto_id)

    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO recetas (producto_id, nombre, categoria, rendimiento_piezas, costo_lote, estado, especificaciones) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (producto_id, nombre, categoria, rendimiento, costo_lote, estado, especificaciones),
    )
    receta_id = cur.lastrowid

    if "ingredientes" in data and isinstance(data["ingredientes"], list):
        for ing in data["ingredientes"]:
            insumo_id = int(ing.get("insumo_id", 0))
            cantidad = float(ing.get("cantidad", 0.0))
            if insumo_id > 0 and cantidad > 0:
                cur.execute(
                    "INSERT INTO receta_ingredientes (receta_id, insumo_id, cantidad) VALUES (?, ?, ?)",
                    (receta_id, insumo_id, cantidad),
                )
        recalcular_costo_receta(cur, receta_id)

    conn.commit()
    conn.close()
    return jsonify({"ok": True, "receta_id": receta_id}), 201


@app.route("/api/recetas/<int:id>", methods=["GET"])
@login_required
@role_required("Propietario", "Gerente de producción")
def api_obtener_receta(id):
    conn = get_db()
    receta = conn.execute(
        """
        SELECT r.id, r.nombre, r.categoria, r.rendimiento_piezas, r.costo_lote, r.estado,
               r.especificaciones, r.producto_id, p.nombre AS producto_vinculado
        FROM recetas r
        LEFT JOIN productos p ON p.id = r.producto_id
        WHERE r.id = ?
        """,
        (id,),
    ).fetchone()
    if not receta:
        conn.close()
        return jsonify({"error": "Receta no encontrada"}), 404

    ingredientes = conn.execute(
        """
        SELECT ri.id, ri.insumo_id, ri.cantidad, i.nombre, i.unidad_medida, i.costo_unitario
        FROM receta_ingredientes ri
        JOIN insumos i ON i.id = ri.insumo_id
        WHERE ri.receta_id = ?
        ORDER BY i.nombre
        """,
        (id,),
    ).fetchall()
    conn.close()

    return jsonify({
        "id": receta["id"],
        "nombre": receta["nombre"],
        "categoria": receta["categoria"],
        "rendimiento_piezas": receta["rendimiento_piezas"],
        "costo_lote": float(receta["costo_lote"] or 0.0),
        "estado": receta["estado"],
        "especificaciones": receta["especificaciones"] or "",
        "producto_id": receta["producto_id"],
        "producto_vinculado": receta["producto_vinculado"],
        "ingredientes": [
            {
                "id": ing["id"],
                "insumo_id": ing["insumo_id"],
                "nombre": ing["nombre"],
                "cantidad": float(ing["cantidad"]),
                "unidad": ing["unidad_medida"],
                "costo_unitario": float(ing["costo_unitario"] or 0.0),
            }
            for ing in ingredientes
        ],
    })


@app.route("/api/recetas/<int:id>", methods=["PUT", "POST"])
@login_required
@role_required("Gerente de producción")
def api_actualizar_receta(id):
    data = request.get_json()
    if not data or not data.get("nombre") or not data.get("categoria"):
        return jsonify({"error": "Nombre y categoría son requeridos"}), 400

    nombre = data["nombre"].strip()
    categoria = data["categoria"].strip()
    rendimiento = int(data.get("rendimiento_piezas", 24))
    costo_lote = float(data.get("costo_lote", 0.0))
    estado = data.get("estado", "Activa")
    especificaciones = (data.get("especificaciones") or "").strip()
    producto_id = data.get("producto_id")
    producto_id = None if producto_id in ("", "null", None) else int(producto_id)

    conn = get_db()
    cur = conn.cursor()
    if not cur.execute("SELECT id FROM recetas WHERE id = ?", (id,)).fetchone():
        conn.close()
        return jsonify({"error": "Receta no encontrada"}), 404

    cur.execute(
        """
        UPDATE recetas
        SET nombre = ?, categoria = ?, rendimiento_piezas = ?, costo_lote = ?, estado = ?, especificaciones = ?, producto_id = ?
        WHERE id = ?
        """,
        (nombre, categoria, rendimiento, costo_lote, estado, especificaciones, producto_id, id),
    )

    if "ingredientes" in data and isinstance(data["ingredientes"], list):
        cur.execute("DELETE FROM receta_ingredientes WHERE receta_id = ?", (id,))
        for ing in data["ingredientes"]:
            insumo_id = int(ing.get("insumo_id", 0))
            cantidad = float(ing.get("cantidad", 0.0))
            if insumo_id > 0 and cantidad > 0:
                cur.execute(
                    "INSERT INTO receta_ingredientes (receta_id, insumo_id, cantidad) VALUES (?, ?, ?)",
                    (id, insumo_id, cantidad),
                )
        recalcular_costo_receta(cur, id)

    conn.commit()
    conn.close()
    return jsonify({"ok": True, "mensaje": "Receta actualizada exitosamente"})


@app.route("/api/recetas/<int:id>", methods=["DELETE"])
@login_required
@role_required("Gerente de producción")
def api_eliminar_receta(id):
    conn = get_db()
    cur = conn.cursor()
    cur.execute("DELETE FROM receta_ingredientes WHERE receta_id = ?", (id,))
    cur.execute("DELETE FROM recetas WHERE id = ?", (id,))
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "mensaje": "Receta eliminada correctamente"})


# ==================== PRODUCCIÓN, PLANEACIÓN, INVENTARIO Y DISTRIBUCIÓN (RF03-RF06, RN04, RN05, RN10) ====================

@app.route("/produccion")
@login_required
@role_required("Propietario", "Gerente de producción", "Encargado de sucursal")
def produccion():
    rol_actual = canonical_role(session.get("rol"))
    incremento_pct = request.args.get("incremento", 12.0, type=float)
    incremento_pct = max(0.0, min(100.0, incremento_pct))

    conn = get_db()
    rows_insumos = conn.execute("SELECT * FROM insumos ORDER BY (stock_actual / stock_maximo) ASC").fetchall()

    insumos = []
    insumos_by_id = {}
    insumos_criticos = 0
    alerta_critica = None

    for r in rows_insumos:
        maximo = r["stock_maximo"] if r["stock_maximo"] > 0 else 100
        porcentaje = round((r["stock_actual"] / maximo) * 100)
        es_critico = r["stock_actual"] <= r["stock_minimo"] or porcentaje <= 35
        if es_critico:
            insumos_criticos += 1
        item = {
            "id": r["id"],
            "nombre": r["nombre"],
            "unidad": r["unidad_medida"],
            "actual": round(r["stock_actual"], 1),
            "minimo": round(r["stock_minimo"], 1),
            "maximo": round(r["stock_maximo"], 1),
            "porcentaje": min(100, max(0, porcentaje)),
            "es_critico": es_critico,
            "costo_unitario": float(r["costo_unitario"] or 0.0),
            "sugerido_compra": round(max(0, maximo - r["stock_actual"]), 1),
        }
        insumos.append(item)
        insumos_by_id[item["id"]] = item
        if es_critico and (alerta_critica is None or "higo" in r["nombre"].lower()):
            alerta_critica = item

    recetas_activas = conn.execute(
        "SELECT id, producto_id, nombre, categoria, rendimiento_piezas, costo_lote FROM recetas WHERE estado = 'Activa' ORDER BY nombre"
    ).fetchall()

    # RF03 / RN04: Proyección de producción semanal basada en ventas históricas por producto + % incremento
    ventas_prod = conn.execute(
        """
        SELECT producto_id, COALESCE(SUM(cantidad), 0) AS vendidas
        FROM detalle_ventas
        GROUP BY producto_id
        """
    ).fetchall()
    vendidas_map = {r["producto_id"]: int(r["vendidas"]) for r in ventas_prod}

    proyeccion_productos = []
    insumos_requeridos_map = {}

    for rec in recetas_activas:
        base_vendidas = vendidas_map.get(rec["producto_id"], 0)
        # Si hay pocas ventas de muestra en BD, proyectar al menos 1 lote base para planeación
        base_semanal = max(base_vendidas, rec["rendimiento_piezas"])
        proyectado = int(math.ceil(base_semanal * (1.0 + incremento_pct / 100.0)))
        lotes_req = max(1, int(math.ceil(proyectado / max(1, rec["rendimiento_piezas"]))))

        proyeccion_productos.append({
            "receta_id": rec["id"],
            "nombre": rec["nombre"],
            "categoria": rec["categoria"],
            "vendidas_base": base_vendidas,
            "proyectadas": proyectado,
            "lotes_sugeridos": lotes_req,
            "piezas_programadas": lotes_req * rec["rendimiento_piezas"],
        })

        # RF04: Explosión de insumos según recetas × lotes sugeridos
        ings = conn.execute(
            "SELECT insumo_id, cantidad FROM receta_ingredientes WHERE receta_id = ?",
            (rec["id"],),
        ).fetchall()
        for ing in ings:
            iid = ing["insumo_id"]
            insumos_requeridos_map[iid] = insumos_requeridos_map.get(iid, 0.0) + float(ing["cantidad"]) * lotes_req

    explosion_insumos = []
    for iid, requerido in insumos_requeridos_map.items():
        ins = insumos_by_id.get(iid)
        if not ins:
            continue
        faltante = max(0.0, round(requerido - ins["actual"], 2))
        explosion_insumos.append({
            "insumo_id": iid,
            "nombre": ins["nombre"],
            "unidad": ins["unidad"],
            "requerido": round(requerido, 2),
            "disponible": ins["actual"],
            "faltante": faltante,
            "suficiente": faltante <= 0,
        })
    explosion_insumos.sort(key=lambda x: (-x["faltante"], x["nombre"]))

    ordenes_rows = conn.execute(
        """
        SELECT op.id, strftime('%H:%M', datetime(op.creado_en, 'localtime')) AS hora,
               strftime('%d/%m', datetime(op.creado_en, 'localtime')) AS fecha,
               r.nombre AS receta, op.lotes, op.piezas_producidas, op.costo_total
        FROM ordenes_produccion op
        JOIN recetas r ON r.id = op.receta_id
        ORDER BY op.id DESC LIMIT 10
        """
    ).fetchall()

    solicitudes_compra_rows = conn.execute(
        """
        SELECT sc.id, sc.cantidad_solicitada, sc.unidad_medida, sc.motivo, sc.estado,
               strftime('%d/%m %H:%M', datetime(sc.creado_en, 'localtime')) AS fecha,
               i.nombre AS insumo_nombre,
               COALESCE(s.nombre, 'Planta') AS sucursal_nombre
        FROM solicitudes_compra sc
        JOIN insumos i ON i.id = sc.insumo_id
        LEFT JOIN sucursales s ON s.id = sc.sucursal_id
        ORDER BY sc.id DESC LIMIT 10
        """
    ).fetchall()

    distribuciones_rows = conn.execute(
        """
        SELECT d.id, strftime('%d/%m %H:%M', datetime(d.creado_en, 'localtime')) AS fecha,
               s.nombre AS sucursal, p.nombre AS producto, d.piezas, d.ruta, d.estado
        FROM distribuciones_sucursal d
        JOIN sucursales s ON s.id = d.sucursal_id
        JOIN productos p ON p.id = d.producto_id
        ORDER BY d.id DESC LIMIT 10
        """
    ).fetchall()

    movimientos_rows = conn.execute(
        """
        SELECT m.id, strftime('%d/%m %H:%M', datetime(m.creado_en, 'localtime')) AS fecha,
               i.nombre AS insumo, i.unidad_medida AS unidad, m.tipo, m.cantidad, m.motivo
        FROM movimientos_insumos m
        JOIN insumos i ON i.id = m.insumo_id
        ORDER BY m.id DESC LIMIT 8
        """
    ).fetchall()

    sucursales_lista = conn.execute("SELECT id, nombre, ruta_distribucion, estado FROM sucursales ORDER BY id").fetchall()
    productos_lista = conn.execute("SELECT id, nombre, stock FROM productos ORDER BY nombre").fetchall()

    total_piezas_prod = conn.execute("SELECT COALESCE(SUM(piezas_producidas), 0) FROM ordenes_produccion").fetchone()[0]
    total_lotes_prod = conn.execute("SELECT COALESCE(SUM(lotes), 0) FROM ordenes_produccion").fetchone()[0]
    costo_estimado = conn.execute("SELECT COALESCE(SUM(costo_total), 0) FROM ordenes_produccion").fetchone()[0]
    conn.close()

    kpis = {
        "piezas_producidas": total_piezas_prod,
        "lotes_programados": total_lotes_prod,
        "insumos_criticos": insumos_criticos,
        "costo_estimado": round(float(costo_estimado), 2),
    }

    return render_template(
        "produccion.html",
        insumos=insumos,
        recetas=recetas_activas,
        ordenes=ordenes_rows,
        solicitudes_compra=solicitudes_compra_rows,
        distribuciones=distribuciones_rows,
        movimientos=movimientos_rows,
        sucursales=sucursales_lista,
        productos=productos_lista,
        proyeccion_productos=proyeccion_productos,
        explosion_insumos=explosion_insumos,
        incremento_pct=incremento_pct,
        alerta_higo=alerta_critica,
        kpis=kpis,
        puede_producir=(rol_actual == "Gerente de producción"),
        puede_solicitar_compra=rol_actual in ("Encargado de sucursal", "Gerente de producción"),
        puede_recibir_compra=(rol_actual == "Gerente de producción"),
    )


@app.route("/api/solicitudes-compra", methods=["GET", "POST"])
@login_required
@role_required("Propietario", "Gerente de producción", "Encargado de sucursal")
def api_solicitudes_compra():
    conn = get_db()
    if request.method == "GET":
        rows = conn.execute(
            """
            SELECT sc.id, sc.insumo_id, sc.cantidad_solicitada, sc.unidad_medida, sc.motivo, sc.estado,
                   strftime('%d/%m/%Y %H:%M', datetime(sc.creado_en, 'localtime')) AS fecha,
                   i.nombre AS insumo_nombre, i.stock_actual, i.stock_minimo, i.stock_maximo,
                   COALESCE(s.nombre, 'Planta') AS sucursal_nombre,
                   COALESCE(e.nombre, 'Encargado') AS solicitante
            FROM solicitudes_compra sc
            JOIN insumos i ON i.id = sc.insumo_id
            LEFT JOIN sucursales s ON s.id = sc.sucursal_id
            LEFT JOIN empleados e ON e.id = sc.empleado_id
            ORDER BY sc.id DESC
            """
        ).fetchall()
        conn.close()
        return jsonify([dict(r) for r in rows])

    rol_actual = canonical_role(session.get("rol"))
    if rol_actual not in ("Encargado de sucursal", "Gerente de producción"):
        conn.close()
        return jsonify({"error": "RN05: Solo el Encargado de sucursal o Gerente de producción pueden generar solicitudes de compra."}), 403

    data = request.get_json() or {}
    insumo_id = data.get("insumo_id")
    cantidad = data.get("cantidad_solicitada") or data.get("cantidad")
    if not insumo_id or not cantidad:
        conn.close()
        return jsonify({"error": "Insumo y cantidad son requeridos"}), 400

    try:
        insumo_id = int(insumo_id)
        cantidad = float(cantidad)
        if cantidad <= 0:
            conn.close()
            return jsonify({"error": "La cantidad debe ser mayor a 0"}), 400
    except (ValueError, TypeError):
        conn.close()
        return jsonify({"error": "Formato de datos no válido"}), 400

    cur = conn.cursor()
    insumo = cur.execute("SELECT id, nombre, unidad_medida, stock_actual, stock_minimo FROM insumos WHERE id = ?", (insumo_id,)).fetchone()
    if not insumo:
        conn.close()
        return jsonify({"error": "Insumo no encontrado"}), 404

    motivo = data.get("motivo") or f"Alerta de stock mínimo (existencia actual: {insumo['stock_actual']} {insumo['unidad_medida']})"
    sucursal_id = data.get("sucursal_id") or session.get("sucursal_id") or 1
    empleado_id = data.get("empleado_id") or session.get("empleado_id")

    cur.execute(
        """
        INSERT INTO solicitudes_compra (insumo_id, sucursal_id, empleado_id, cantidad_solicitada, unidad_medida, motivo, estado)
        VALUES (?, ?, ?, ?, ?, ?, 'Pendiente')
        """,
        (insumo_id, sucursal_id, empleado_id, cantidad, insumo["unidad_medida"], motivo),
    )
    solicitud_id = cur.lastrowid
    conn.commit()
    conn.close()

    return jsonify({
        "ok": True,
        "solicitud_id": solicitud_id,
        "mensaje": f"Orden de compra #SC-{solicitud_id:03d} generada para {cantidad} {insumo['unidad_medida']} de {insumo['nombre']}.",
    })


@app.route("/api/solicitudes-compra/<int:id>/recibir", methods=["POST"])
@login_required
@role_required("Gerente de producción")
def api_recibir_solicitud_compra(id):
    """Diagrama de Casos de Uso & Actividades: Solo el Gerente de producción confirma entrega de insumos."""
    conn = get_db()
    cur = conn.cursor()
    sol = cur.execute("SELECT * FROM solicitudes_compra WHERE id = ?", (id,)).fetchone()
    if not sol:
        conn.close()
        return jsonify({"error": "Solicitud no encontrada"}), 404
    if sol["estado"] == "Entregada":
        conn.close()
        return jsonify({"error": "Esta orden ya fue entregada y sumada al inventario."}), 400

    cur.execute("UPDATE insumos SET stock_actual = stock_actual + ? WHERE id = ?", (sol["cantidad_solicitada"], sol["insumo_id"]))
    cur.execute("UPDATE solicitudes_compra SET estado = 'Entregada' WHERE id = ?", (id,))
    cur.execute(
        "INSERT INTO movimientos_insumos (insumo_id, tipo, cantidad, motivo, usuario_id) VALUES (?, 'Entrada', ?, ?, ?)",
        (sol["insumo_id"], sol["cantidad_solicitada"], f"Recepción orden #SC-{id:03d}", session.get("user_id")),
    )
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "mensaje": "Entrega de insumos confirmada y stock actualizado en almacén."})


@app.route("/api/produccion", methods=["POST"])
@login_required
@role_required("Gerente de producción")
def api_elaborar_lote():
    data = request.get_json()
    if not data or "receta_id" not in data:
        return jsonify({"error": "Receta no especificada"}), 400

    try:
        receta_id = int(data["receta_id"])
        lotes = int(data.get("lotes", 1))
        if lotes <= 0:
            return jsonify({"error": "El número de lotes debe ser mayor a 0"}), 400
    except (ValueError, TypeError):
        return jsonify({"error": "Formato de datos no válido"}), 400

    conn = get_db()
    cur = conn.cursor()
    try:
        receta = cur.execute("SELECT * FROM recetas WHERE id = ?", (receta_id,)).fetchone()
        if not receta:
            conn.close()
            return jsonify({"error": "Receta no encontrada"}), 404

        ingredientes = cur.execute(
            """
            SELECT ri.cantidad, i.id AS insumo_id, i.nombre, i.stock_actual, i.stock_minimo, i.unidad_medida, i.costo_unitario
            FROM receta_ingredientes ri
            JOIN insumos i ON i.id = ri.insumo_id
            WHERE ri.receta_id = ?
            """,
            (receta_id,),
        ).fetchall()
        if not ingredientes:
            conn.close()
            return jsonify({"error": "La receta seleccionada no tiene ingredientes configurados"}), 400

        costo_total = 0.0
        for ing in ingredientes:
            necesario = ing["cantidad"] * lotes
            if ing["stock_actual"] < necesario:
                conn.close()
                return jsonify({
                    "error": f"Insumo insuficiente para '{ing['nombre']}'. Se requieren {necesario:.2f} {ing['unidad_medida']}, disponible: {ing['stock_actual']:.2f} {ing['unidad_medida']}."
                }), 400
            costo_total += necesario * float(ing["costo_unitario"] or 0.0)

        alertas = []
        for ing in ingredientes:
            necesario = ing["cantidad"] * lotes
            nuevo_stock = ing["stock_actual"] - necesario
            cur.execute("UPDATE insumos SET stock_actual = ? WHERE id = ?", (nuevo_stock, ing["insumo_id"]))
            cur.execute(
                "INSERT INTO movimientos_insumos (insumo_id, tipo, cantidad, motivo, usuario_id) VALUES (?, 'Salida', ?, ?, ?)",
                (ing["insumo_id"], round(necesario, 2), f"Producción {lotes} lote(s) {receta['nombre']}", session.get("user_id")),
            )
            if nuevo_stock <= ing["stock_minimo"]:
                alertas.append(f"{ing['nombre']} ({nuevo_stock:.1f} {ing['unidad_medida']})")

        piezas_producidas = receta["rendimiento_piezas"] * lotes
        if receta["producto_id"]:
            cur.execute("UPDATE productos SET stock = stock + ? WHERE id = ?", (piezas_producidas, receta["producto_id"]))

        cur.execute(
            "INSERT INTO ordenes_produccion (receta_id, lotes, piezas_producidas, costo_total) VALUES (?, ?, ?, ?)",
            (receta_id, lotes, piezas_producidas, round(costo_total, 2)),
        )
        orden_id = cur.lastrowid
        conn.commit()
        conn.close()

        return jsonify({
            "ok": True,
            "orden_id": orden_id,
            "receta": receta["nombre"],
            "lotes": lotes,
            "piezas": piezas_producidas,
            "costo": round(costo_total, 2),
            "alertas_minimo": alertas,
        })
    except Exception as e:
        conn.rollback()
        conn.close()
        return jsonify({"error": f"Error al procesar la producción: {str(e)}"}), 500


@app.route("/api/insumos/reabastecer", methods=["POST"])
@login_required
@role_required("Gerente de producción")
def api_reabastecer_insumo():
    data = request.get_json()
    if not data or "insumo_id" not in data or "cantidad" not in data:
        return jsonify({"error": "Datos incompletos"}), 400

    try:
        insumo_id = int(data["insumo_id"])
        cantidad = float(data["cantidad"])
        if cantidad <= 0:
            return jsonify({"error": "La cantidad debe ser mayor a 0"}), 400
    except (ValueError, TypeError):
        return jsonify({"error": "Valores no válidos"}), 400

    motivo = (data.get("motivo") or "Entrada manual / compra recibida").strip()
    conn = get_db()
    cur = conn.cursor()
    insumo = cur.execute("SELECT * FROM insumos WHERE id = ?", (insumo_id,)).fetchone()
    if not insumo:
        conn.close()
        return jsonify({"error": "Insumo no encontrado"}), 404

    nuevo_stock = min(insumo["stock_maximo"], insumo["stock_actual"] + cantidad)
    cur.execute("UPDATE insumos SET stock_actual = ? WHERE id = ?", (nuevo_stock, insumo_id))
    cur.execute(
        "INSERT INTO movimientos_insumos (insumo_id, tipo, cantidad, motivo, usuario_id) VALUES (?, 'Entrada', ?, ?, ?)",
        (insumo_id, cantidad, motivo, session.get("user_id")),
    )
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "insumo": insumo["nombre"], "nuevo_stock": round(nuevo_stock, 1)})


@app.route("/api/insumos/salida", methods=["POST"])
@login_required
@role_required("Gerente de producción")
def api_salida_insumo():
    """RF05: Registrar salida manual de insumo (uso en producción / merma) y alertar si alcanza mínimo."""
    data = request.get_json() or {}
    if "insumo_id" not in data or "cantidad" not in data:
        return jsonify({"error": "Insumo y cantidad son obligatorios"}), 400
    try:
        insumo_id = int(data["insumo_id"])
        cantidad = float(data["cantidad"])
        if cantidad <= 0:
            return jsonify({"error": "La cantidad debe ser mayor a 0"}), 400
    except (ValueError, TypeError):
        return jsonify({"error": "Valores no válidos"}), 400

    motivo = (data.get("motivo") or "Salida manual de almacén").strip()
    conn = get_db()
    cur = conn.cursor()
    insumo = cur.execute("SELECT * FROM insumos WHERE id = ?", (insumo_id,)).fetchone()
    if not insumo:
        conn.close()
        return jsonify({"error": "Insumo no encontrado"}), 404
    if insumo["stock_actual"] < cantidad:
        conn.close()
        return jsonify({"error": f"Existencia insuficiente. Disponible: {insumo['stock_actual']} {insumo['unidad_medida']}"}), 400

    nuevo_stock = round(insumo["stock_actual"] - cantidad, 2)
    cur.execute("UPDATE insumos SET stock_actual = ? WHERE id = ?", (nuevo_stock, insumo_id))
    cur.execute(
        "INSERT INTO movimientos_insumos (insumo_id, tipo, cantidad, motivo, usuario_id) VALUES (?, 'Salida', ?, ?, ?)",
        (insumo_id, cantidad, motivo, session.get("user_id")),
    )
    alerta_minimo = nuevo_stock <= insumo["stock_minimo"]
    conn.commit()
    conn.close()
    return jsonify({
        "ok": True,
        "insumo": insumo["nombre"],
        "nuevo_stock": nuevo_stock,
        "alerta_minimo": alerta_minimo,
    })


@app.route("/api/distribuciones", methods=["POST"])
@login_required
@role_required("Gerente de producción")
def api_crear_distribucion():
    """RF06 & RN10: Programar distribución diaria de producto terminado desde planta hacia cada sucursal."""
    data = request.get_json() or {}
    try:
        sucursal_id = int(data.get("sucursal_id", 0))
        producto_id = int(data.get("producto_id", 0))
        piezas = int(data.get("piezas", 0))
        if sucursal_id <= 0 or producto_id <= 0 or piezas <= 0:
            return jsonify({"error": "Sucursal, producto y piezas (>0) son obligatorios"}), 400
    except (ValueError, TypeError):
        return jsonify({"error": "Datos no válidos"}), 400

    estado = data.get("estado", "Programada")
    conn = get_db()
    cur = conn.cursor()
    suc = cur.execute("SELECT id, nombre, ruta_distribucion FROM sucursales WHERE id = ?", (sucursal_id,)).fetchone()
    prod = cur.execute("SELECT id, nombre FROM productos WHERE id = ?", (producto_id,)).fetchone()
    if not suc or not prod:
        conn.close()
        return jsonify({"error": "Sucursal o producto no encontrado"}), 404

    ruta = (data.get("ruta") or suc["ruta_distribucion"] or "Ruta Oriente").strip()
    cur.execute(
        "INSERT INTO distribuciones_sucursal (sucursal_id, producto_id, piezas, ruta, estado) VALUES (?, ?, ?, ?, ?)",
        (sucursal_id, producto_id, piezas, ruta, estado),
    )
    dist_id = cur.lastrowid
    conn.commit()
    conn.close()
    return jsonify({
        "ok": True,
        "distribucion_id": dist_id,
        "mensaje": f"Distribución #{dist_id} programada: {piezas} pzas de {prod['nombre']} a {suc['nombre']} ({ruta}).",
    }), 201


# ==================== PERSONAL, ASISTENCIA (RN07) Y USUARIOS/ROLES (RF07, RF08, RF14) ====================

@app.route("/personal")
@login_required
@role_required("Propietario", "Administración/RH", "Encargado de sucursal", "Gerente de producción", "Cajero")
def personal():
    rol_actual = canonical_role(session.get("rol"))
    mi_empleado_id = session.get("empleado_id")
    mi_sucursal_id = session.get("sucursal_id")

    conn = get_db()

    # Mi registro de asistencia de hoy (para entrada/salida RN07)
    mi_asistencia = None
    if mi_empleado_id:
        row_mi = conn.execute(
            """
            SELECT id, hora_entrada, hora_salida, estado
            FROM asistencias
            WHERE empleado_id = ? AND (fecha = DATE('now', 'localtime') OR fecha = DATE('now'))
            ORDER BY id DESC LIMIT 1
            """,
            (mi_empleado_id,),
        ).fetchone()
        if row_mi:
            mi_asistencia = dict(row_mi)

    # Mis solicitudes de horas extra (para Cajero / Encargado)
    mis_solicitudes = []
    if mi_empleado_id:
        mis_solicitudes = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, fecha, horas, monto, motivo, estado
                FROM solicitudes_horas_extra
                WHERE empleado_id = ?
                ORDER BY id DESC LIMIT 10
                """,
                (mi_empleado_id,),
            ).fetchall()
        ]

    # Solicitudes pendientes por autorizar (RN06: Gerente de producción / Propietario)
    solicitudes_por_autorizar = []
    if rol_actual in ("Gerente de producción", "Propietario"):
        sol_rows = conn.execute(
            """
            SELECT she.id, she.empleado_id, e.nombre, e.area, she.horas, she.monto, she.motivo, she.fecha
            FROM solicitudes_horas_extra she
            JOIN empleados e ON e.id = she.empleado_id
            WHERE she.estado = 'Pendiente'
            ORDER BY she.id DESC
            """
        ).fetchall()
        solicitudes_por_autorizar = [dict(r) for r in sol_rows]

    # Empleados visibles según rol
    if rol_actual == "Cajero":
        rows = conn.execute(
            """
            SELECT e.id, e.nombre, e.puesto, e.area, e.sucursal_id, e.salario_quincenal, e.tarifa_hora_extra,
                   COALESCE(a.hora_entrada, '—') AS entrada,
                   COALESCE(a.hora_salida, '—') AS salida,
                   COALESCE(a.estado, 'Sin registro') AS estado_asistencia
            FROM empleados e
            LEFT JOIN asistencias a ON a.empleado_id = e.id AND a.fecha = DATE('now', 'localtime')
            WHERE e.id = ?
            """,
            (mi_empleado_id or -1,),
        ).fetchall()
    elif rol_actual == "Encargado de sucursal":
        rows = conn.execute(
            """
            SELECT e.id, e.nombre, e.puesto, e.area, e.sucursal_id, e.salario_quincenal, e.tarifa_hora_extra,
                   COALESCE(a.hora_entrada, '—') AS entrada,
                   COALESCE(a.hora_salida, '—') AS salida,
                   COALESCE(a.estado, 'Sin registro') AS estado_asistencia
            FROM empleados e
            LEFT JOIN asistencias a ON a.empleado_id = e.id AND a.fecha = DATE('now', 'localtime')
            WHERE e.estado = 'Activo' AND (e.sucursal_id = ? OR e.id = ?)
            ORDER BY e.nombre
            """,
            (mi_sucursal_id, mi_empleado_id or -1),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT e.id, e.nombre, e.puesto, e.area, e.sucursal_id, e.salario_quincenal, e.tarifa_hora_extra,
                   COALESCE(a.hora_entrada, '—') AS entrada,
                   COALESCE(a.hora_salida, '—') AS salida,
                   COALESCE(a.estado, 'Sin registro') AS estado_asistencia
            FROM empleados e
            LEFT JOIN asistencias a ON a.empleado_id = e.id AND a.fecha = DATE('now', 'localtime')
            WHERE e.estado = 'Activo'
            ORDER BY e.area, e.nombre
            """
        ).fetchall()

    empleados = []
    presentes = retardos = ausentes = 0
    for r in rows:
        partes = r["nombre"].split()
        iniciales = (partes[0][0] + (partes[1][0] if len(partes) > 1 else "")).upper()
        estado_asis = r["estado_asistencia"]
        if estado_asis == "Presente":
            presentes += 1
        elif estado_asis == "Retardo":
            retardos += 1
        else:
            ausentes += 1
        empleados.append({
            "id": r["id"],
            "iniciales": iniciales,
            "nombre": r["nombre"],
            "puesto": r["puesto"],
            "area": r["area"],
            "salario_semanal": round(float(r["salario_quincenal"] or 0.0) / 2.0, 2),
            "tarifa_extra": float(r["tarifa_hora_extra"] or 120.0),
            "entrada": r["entrada"],
            "salida": r["salida"],
            "estado": estado_asis,
        })

    total = len(empleados)
    kpis = {
        "total_colaboradores": total,
        "activos_hoy": presentes + retardos,
        "porcentaje_asistencia": round(((presentes + retardos) / total * 100), 1) if total else 0.0,
        "retardos": retardos,
        "ausentes": ausentes,
    }

    # Usuarios y roles (RF14) visibles para Administración/RH y Propietario
    usuarios_lista = []
    if rol_actual in ("Administración/RH", "Propietario"):
        usuarios_lista = [
            dict(u)
            for u in conn.execute(
                """
                SELECT u.id, u.nombre, u.email, u.rol, u.sucursal_id, u.empleado_id,
                       COALESCE(s.nombre, 'Planta / General') AS sucursal_nombre
                FROM usuarios u
                LEFT JOIN sucursales s ON s.id = u.sucursal_id
                ORDER BY u.id
                """
            ).fetchall()
        ]

    sucursales = conn.execute("SELECT id, nombre FROM sucursales ORDER BY id").fetchall()
    empleados_todos = conn.execute("SELECT id, nombre, puesto, tarifa_hora_extra FROM empleados WHERE estado = 'Activo' ORDER BY nombre").fetchall()
    conn.close()

    return render_template(
        "personal.html",
        empleados=empleados,
        empleados_todos=empleados_todos,
        kpis=kpis,
        sucursales=sucursales,
        mi_empleado_id=mi_empleado_id,
        mi_asistencia=mi_asistencia,
        mis_solicitudes=mis_solicitudes,
        solicitudes_por_autorizar=solicitudes_por_autorizar,
        usuarios_lista=usuarios_lista,
        puede_crear_empleado=(rol_actual == "Administración/RH"),
        puede_cambiar_estado=rol_actual in ("Administración/RH", "Encargado de sucursal"),
        puede_ver_salarios=rol_actual in ("Administración/RH", "Propietario"),
        puede_gestionar_usuarios=(rol_actual == "Administración/RH"),
        puede_ver_usuarios=rol_actual in ("Administración/RH", "Propietario"),
        puede_autorizar_he=rol_actual in ("Gerente de producción", "Propietario"),
        puede_solicitar_he=rol_actual in ("Cajero", "Encargado de sucursal", "Gerente de producción", "Administración/RH"),
    )


@app.route("/api/personal/empleados", methods=["POST"])
@login_required
@role_required("Administración/RH")
def api_agregar_empleado():
    data = request.get_json()
    if not data or not data.get("nombre") or not data.get("puesto") or not data.get("area"):
        return jsonify({"error": "Nombre, puesto y área son obligatorios"}), 400

    nombre = data["nombre"].strip()
    puesto = data["puesto"].strip()
    area = data["area"].strip()
    sucursal_id = data.get("sucursal_id") or None
    sucursal_id = int(sucursal_id) if sucursal_id not in ("", None) else None
    # Aceptar salario semanal (RF09/RN11) o salario quincenal
    if "salario_semanal" in data and data["salario_semanal"] not in ("", None):
        salario_quincenal = float(data["salario_semanal"]) * 2.0
    else:
        salario_quincenal = float(data.get("salario_quincenal", 6000.0))
    tarifa_extra = float(data.get("tarifa_hora_extra", 120.0))

    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO empleados (nombre, puesto, area, sucursal_id, salario_quincenal, tarifa_hora_extra, estado) VALUES (?, ?, ?, ?, ?, ?, 'Activo')",
        (nombre, puesto, area, sucursal_id, salario_quincenal, tarifa_extra),
    )
    empleado_id = cur.lastrowid
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "empleado_id": empleado_id, "nombre": nombre}), 201


@app.route("/api/usuarios", methods=["POST"])
@login_required
@role_required("Administración/RH")
def api_crear_usuario():
    """RF14: Crear usuario y asignar rol diferenciado."""
    data = request.get_json() or {}
    nombre = (data.get("nombre") or "").strip()
    email = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""
    rol = canonical_role(data.get("rol") or "Cajero")
    sucursal_id = data.get("sucursal_id") or None
    sucursal_id = int(sucursal_id) if sucursal_id not in ("", None) else None
    empleado_id = data.get("empleado_id") or None
    empleado_id = int(empleado_id) if empleado_id not in ("", None) else None

    if not nombre or not email or len(password) < 6:
        return jsonify({"error": "Nombre, correo válido y contraseña (mín. 6 caracteres) son obligatorios."}), 400
    if rol not in ("Propietario", "Gerente de producción", "Encargado de sucursal", "Cajero", "Administración/RH"):
        return jsonify({"error": "Rol no válido."}), 400

    conn = get_db()
    cur = conn.cursor()
    if cur.execute("SELECT id FROM usuarios WHERE LOWER(email) = ?", (email,)).fetchone():
        conn.close()
        return jsonify({"error": "Ya existe un usuario registrado con ese correo."}), 400

    cur.execute(
        "INSERT INTO usuarios (nombre, email, password_hash, rol, sucursal_id, empleado_id) VALUES (?, ?, ?, ?, ?, ?)",
        (nombre, email, generate_password_hash(password), rol, sucursal_id, empleado_id),
    )
    uid = cur.lastrowid
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "usuario_id": uid, "mensaje": f"Usuario {email} creado con rol {rol}."}), 201


@app.route("/api/usuarios/<int:uid>", methods=["PUT"])
@login_required
@role_required("Administración/RH")
def api_actualizar_usuario(uid):
    """RF14: Actualizar rol o sucursal de un usuario."""
    data = request.get_json() or {}
    rol = canonical_role(data.get("rol") or "")
    if rol not in ("Propietario", "Gerente de producción", "Encargado de sucursal", "Cajero", "Administración/RH"):
        return jsonify({"error": "Rol no válido."}), 400

    conn = get_db()
    cur = conn.cursor()
    if not cur.execute("SELECT id FROM usuarios WHERE id = ?", (uid,)).fetchone():
        conn.close()
        return jsonify({"error": "Usuario no encontrado"}), 404
    cur.execute("UPDATE usuarios SET rol = ? WHERE id = ?", (rol, uid))
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "mensaje": f"Rol actualizado a {rol}."})


@app.route("/api/asistencia", methods=["GET", "POST"])
@login_required
def api_asistencia():
    """RF08 & RN07: Control de entrada y salida única por turno."""
    conn = get_db()
    cur = conn.cursor()

    if request.method == "GET":
        id_empleado = request.args.get("id_empleado") or request.args.get("empleado_id")
        if id_empleado:
            try:
                emp_id = int(id_empleado)
            except (ValueError, TypeError):
                conn.close()
                return jsonify({"ok": False, "error": "id_empleado no válido"}), 400
            registro = cur.execute(
                "SELECT * FROM ASISTENCIA WHERE id_empleado = ? AND (fecha = DATE('now', 'localtime') OR fecha = DATE('now'))",
                (emp_id,),
            ).fetchone()
            conn.close()
            if registro:
                return jsonify({"ok": True, "registrado": True, "asistencia": dict(registro)})
            return jsonify({"ok": True, "registrado": False, "asistencia": None})
        registros = cur.execute(
            """
            SELECT a.*, e.nombre, e.puesto, e.area
            FROM ASISTENCIA a
            JOIN empleados e ON a.id_empleado = e.id
            WHERE a.fecha = DATE('now', 'localtime') OR a.fecha = DATE('now')
            ORDER BY a.id_asistencia DESC
            """
        ).fetchall()
        conn.close()
        return jsonify({"ok": True, "asistencias": [dict(r) for r in registros]})

    data = request.get_json(silent=True) or request.form.to_dict()
    if not data:
        conn.close()
        return jsonify({"ok": False, "error": "Petición vacía"}), 400

    rol_actual = canonical_role(session.get("rol"))
    id_empleado = data.get("id_empleado") or data.get("empleado_id") or session.get("empleado_id")
    if rol_actual == "Cajero" and session.get("empleado_id"):
        id_empleado = session.get("empleado_id")

    if not id_empleado:
        conn.close()
        return jsonify({"ok": False, "error": "Tu usuario no tiene un expediente de empleado vinculado."}), 400

    try:
        id_empleado = int(id_empleado)
    except (ValueError, TypeError):
        conn.close()
        return jsonify({"ok": False, "error": "id_empleado inválido"}), 400

    existente = cur.execute(
        "SELECT * FROM ASISTENCIA WHERE id_empleado = ? AND (fecha = DATE('now', 'localtime') OR fecha = DATE('now'))",
        (id_empleado,),
    ).fetchone()

    tipo = str(data.get("tipo", "entrada")).lower()
    hora_actual = datetime.now().strftime("%H:%M")
    hora = data.get("hora", hora_actual)
    estado = data.get("estado", "Presente")

    if tipo in ("salida", "checkout") or data.get("hora_salida"):
        if not existente:
            conn.close()
            return jsonify({"ok": False, "error": "RN07: Debes registrar tu entrada antes de marcar salida."}), 400
        if existente["hora_salida"] and existente["hora_salida"] not in ("", "—"):
            conn.close()
            return jsonify({"ok": False, "error": "RN07: Ya registraste tu salida en este turno."}), 400
        hora_salida = data.get("hora_salida", hora)
        cur.execute("UPDATE asistencias SET hora_salida = ? WHERE id = ?", (hora_salida, existente["id_asistencia"]))
        conn.commit()
        conn.close()
        return jsonify({
            "ok": True,
            "mensaje": f"Hora de salida registrada correctamente ({hora_salida}).",
            "id_asistencia": existente["id_asistencia"],
            "hora_salida": hora_salida,
        })

    if existente:
        conn.close()
        return jsonify({
            "ok": False,
            "error": "RN07: El colaborador ya cuenta con registro de entrada el día de hoy.",
            "existente": dict(existente),
        }), 400

    cur.execute(
        """
        INSERT INTO asistencias (empleado_id, fecha, hora_entrada, estado, horas_extra)
        VALUES (?, DATE('now', 'localtime'), ?, ?, ?)
        """,
        (id_empleado, hora, estado, float(data.get("horas_extra", 0.0))),
    )
    nuevo_id = cur.lastrowid
    conn.commit()
    conn.close()
    return jsonify({
        "ok": True,
        "mensaje": f"Entrada registrada exitosamente ({hora}).",
        "id_asistencia": nuevo_id,
        "id_empleado": id_empleado,
        "hora_entrada": hora,
        "estado": estado,
    }), 201


@app.route("/api/personal/asistencias", methods=["POST"])
@login_required
@role_required("Administración/RH", "Encargado de sucursal")
def api_actualizar_asistencia():
    data = request.get_json()
    if not data or "empleado_id" not in data or "estado" not in data:
        return jsonify({"error": "Datos incompletos"}), 400

    empleado_id = int(data["empleado_id"])
    nuevo_estado = data["estado"]
    hora_entrada = "—" if nuevo_estado == "Ausente" else data.get("hora_entrada", datetime.now().strftime("%H:%M"))

    conn = get_db()
    cur = conn.cursor()
    existente = cur.execute(
        "SELECT id, hora_entrada FROM asistencias WHERE empleado_id = ? AND fecha = DATE('now', 'localtime')",
        (empleado_id,),
    ).fetchone()

    if existente:
        hora_keep = "—" if nuevo_estado == "Ausente" else (existente["hora_entrada"] if existente["hora_entrada"] not in (None, "", "—") else hora_entrada)
        cur.execute("UPDATE asistencias SET estado = ?, hora_entrada = ? WHERE id = ?", (nuevo_estado, hora_keep, existente["id"]))
    else:
        cur.execute(
            "INSERT INTO asistencias (empleado_id, fecha, hora_entrada, estado) VALUES (?, DATE('now', 'localtime'), ?, ?)",
            (empleado_id, hora_entrada, nuevo_estado),
        )
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "estado": nuevo_estado})


# ==================== NÓMINA SEMANAL Y HORAS EXTRA (RF09, RN06, RN11, RNF04) ====================

def calcular_desglose_nomina_semanal(conn):
    """RF09 & RN11: Calcula nómina semanal = salario base semanal + horas extra autorizadas - descuentos por faltas/retardos."""
    empleados_activos_rows = conn.execute(
        """
        SELECT e.id, e.nombre, e.puesto, e.area, e.sucursal_id, e.salario_quincenal, e.tarifa_hora_extra,
               s.nombre AS sucursal_nombre
        FROM empleados e
        LEFT JOIN sucursales s ON s.id = e.sucursal_id
        WHERE e.estado = 'Activo'
        ORDER BY e.area, e.nombre
        """
    ).fetchall()

    desglose = []
    totales = {
        "total_empleados": len(empleados_activos_rows),
        "salario_base": 0.0,
        "horas_extra": 0.0,
        "monto_horas_extra": 0.0,
        "descuentos": 0.0,
        "total_neto": 0.0,
    }

    for emp in empleados_activos_rows:
        emp_id = emp["id"]
        salario_semanal = round(float(emp["salario_quincenal"] or 0.0) / 2.0, 2)
        salario_diario = salario_semanal / 6.0

        he_info = conn.execute(
            "SELECT COALESCE(SUM(horas), 0), COALESCE(SUM(monto), 0) FROM solicitudes_horas_extra WHERE empleado_id = ? AND estado = 'Aprobada'",
            (emp_id,),
        ).fetchone()
        h_extra = float(he_info[0])
        m_extra = round(float(he_info[1]), 2)

        # Descuentos por faltas y retardos de los últimos 7 días
        inc = conn.execute(
            """
            SELECT
                SUM(CASE WHEN estado = 'Ausente' THEN 1 ELSE 0 END) AS faltas,
                SUM(CASE WHEN estado = 'Retardo' THEN 1 ELSE 0 END) AS retardos
            FROM asistencias
            WHERE empleado_id = ? AND fecha >= DATE('now', 'localtime', '-7 days')
            """,
            (emp_id,),
        ).fetchone()
        faltas = int(inc["faltas"] or 0)
        retardos = int(inc["retardos"] or 0)
        descuento = round(faltas * salario_diario + retardos * (salario_diario * 0.25), 2)
        total_emp = round(max(0.0, salario_semanal + m_extra - descuento), 2)

        totales["salario_base"] += salario_semanal
        totales["horas_extra"] += h_extra
        totales["monto_horas_extra"] += m_extra
        totales["descuentos"] += descuento
        totales["total_neto"] += total_emp

        partes = emp["nombre"].split()
        iniciales = (partes[0][0] + (partes[1][0] if len(partes) > 1 else "")).upper()

        desglose.append({
            "id": emp_id,
            "nombre": emp["nombre"],
            "iniciales": iniciales,
            "puesto": emp["puesto"],
            "area": emp["area"],
            "sucursal": emp["sucursal_nombre"] or "Planta / Matriz",
            "salario_base": salario_semanal,
            "tarifa_hora_extra": float(emp["tarifa_hora_extra"] or 120.0),
            "horas_extra": h_extra,
            "monto_horas_extra": m_extra,
            "faltas": faltas,
            "retardos": retardos,
            "descuentos": descuento,
            "total_pagar": total_emp,
            "tiene_horas_extra": h_extra > 0,
        })

    for k in ("salario_base", "monto_horas_extra", "descuentos", "total_neto"):
        totales[k] = round(totales[k], 2)

    return desglose, totales


@app.route("/nomina")
@login_required
@role_required("Administración/RH", "Propietario")
def nomina():
    rol_actual = canonical_role(session.get("rol"))
    conn = get_db()

    solicitudes_rows = conn.execute(
        """
        SELECT she.id, she.empleado_id, e.nombre, e.area, she.horas, she.monto, she.motivo, she.fecha
        FROM solicitudes_horas_extra she
        JOIN empleados e ON e.id = she.empleado_id
        WHERE she.estado = 'Pendiente'
        ORDER BY she.id DESC
        """
    ).fetchall()

    solicitudes = []
    for s in solicitudes_rows:
        partes = s["nombre"].split()
        iniciales = (partes[0][0] + (partes[1][0] if len(partes) > 1 else "")).upper()
        solicitudes.append({
            "id": s["id"],
            "iniciales": iniciales,
            "nombre": s["nombre"],
            "area": s["area"],
            "horas": s["horas"],
            "monto": round(float(s["monto"]), 2),
            "motivo": s["motivo"] or "Horas extra operativas",
        })

    nomina_por_area_rows = conn.execute(
        """
        SELECT area, SUM(salario_quincenal / 2.0) AS monto, COUNT(*) AS count
        FROM empleados
        WHERE estado = 'Activo'
        GROUP BY area
        ORDER BY monto DESC
        """
    ).fetchall()
    salarios_base_totales = sum(r["monto"] for r in nomina_por_area_rows) or 1.0
    areas = [
        {
            "area": r["area"],
            "monto": round(float(r["monto"]), 2),
            "porcentaje": round((r["monto"] / salarios_base_totales) * 100),
            "empleados": r["count"],
        }
        for r in nomina_por_area_rows
    ]

    desglose_empleados, totales_desglose = calcular_desglose_nomina_semanal(conn)

    horas_pendientes = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(horas), 0) FROM solicitudes_horas_extra WHERE estado = 'Pendiente'"
    ).fetchone()

    ahora = datetime.now()
    inicio_sem = ahora - timedelta(days=ahora.weekday())
    fin_sem = inicio_sem + timedelta(days=6)
    num_sem = ahora.isocalendar()[1]
    periodo_sugerido = f"Semana {num_sem} · {inicio_sem.strftime('%d/%m')} al {fin_sem.strftime('%d/%m/%Y')}"
    periodo_resumido = f"Sem {num_sem} ({inicio_sem.strftime('%d/%m')}–{fin_sem.strftime('%d/%m')})"

    kpis = {
        "nomina_estimada": totales_desglose["total_neto"],
        "horas_extra_total": totales_desglose["horas_extra"],
        "monto_horas_extra": totales_desglose["monto_horas_extra"],
        "descuentos_total": totales_desglose["descuentos"],
        "solicitudes_pendientes": horas_pendientes[0],
        "horas_pendientes": float(horas_pendientes[1]),
        "periodo": periodo_resumido,
        "periodo_completo": periodo_sugerido,
    }

    empleados = conn.execute(
        "SELECT id, nombre, puesto, tarifa_hora_extra FROM empleados WHERE estado = 'Activo' ORDER BY nombre"
    ).fetchall()

    historial_rows = conn.execute(
        """
        SELECT id, periodo, strftime('%d/%m/%Y %H:%M', datetime(fecha_procesado, 'localtime')) AS fecha,
               total_salarios, total_horas_extra, COALESCE(total_descuentos, 0) AS total_descuentos,
               total_neto, num_empleados, estado, notas
        FROM periodos_nomina
        ORDER BY id DESC
        """
    ).fetchall()
    conn.close()

    return render_template(
        "nomina.html",
        solicitudes=solicitudes,
        areas=areas,
        kpis=kpis,
        empleados=empleados,
        desglose_empleados=desglose_empleados,
        totales_desglose=totales_desglose,
        historial_nominas=[dict(r) for r in historial_rows],
        periodo_sugerido=periodo_sugerido,
        puede_procesar_nomina=(rol_actual == "Administración/RH"),
        puede_autorizar_he=(rol_actual in ("Propietario", "Gerente de producción")),
        puede_solicitar_he=(rol_actual == "Administración/RH"),
    )


@app.route("/api/nomina/procesar", methods=["POST"])
@login_required
@role_required("Administración/RH")
def api_procesar_nomina():
    """RF09, RN11, RNF04: Solo Administración/RH calcula y cierra la nómina semanal."""
    data = request.get_json() or {}
    periodo = (data.get("periodo") or "Semana Actual").strip()
    notas = (data.get("notas") or "").strip()

    conn = get_db()
    cur = conn.cursor()
    desglose, totales = calcular_desglose_nomina_semanal(conn)
    if not desglose:
        conn.close()
        return jsonify({"error": "No hay colaboradores activos registrados para procesar la nómina"}), 400

    cur.execute(
        """
        INSERT INTO periodos_nomina (periodo, total_salarios, total_horas_extra, total_descuentos, total_neto, num_empleados, estado, notas)
        VALUES (?, ?, ?, ?, ?, ?, 'Procesada', ?)
        """,
        (
            periodo,
            totales["salario_base"],
            totales["monto_horas_extra"],
            totales["descuentos"],
            totales["total_neto"],
            totales["total_empleados"],
            notas,
        ),
    )
    periodo_id = cur.lastrowid

    for d in desglose:
        cur.execute(
            """
            INSERT INTO detalle_nomina_empleados (periodo_id, empleado_id, salario_base, horas_extra, monto_horas_extra, descuentos, total_pagar)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (periodo_id, d["id"], d["salario_base"], d["horas_extra"], d["monto_horas_extra"], d["descuentos"], d["total_pagar"]),
        )

    cur.execute("UPDATE solicitudes_horas_extra SET estado = 'Pagada' WHERE estado = 'Aprobada'")
    conn.commit()
    conn.close()

    return jsonify({
        "ok": True,
        "periodo_id": periodo_id,
        "mensaje": f"Nómina semanal '{periodo}' calculada y procesada por ${totales['total_neto']:,.2f} MXN (descuentos aplicados: ${totales['descuentos']:,.2f}).",
        "total_neto": totales["total_neto"],
        "num_empleados": totales["total_empleados"],
    })


@app.route("/api/nomina/periodos/<int:id>", methods=["GET"])
@login_required
@role_required("Administración/RH", "Propietario")
def api_detalle_periodo_nomina(id):
    conn = get_db()
    periodo = conn.execute("SELECT * FROM periodos_nomina WHERE id = ?", (id,)).fetchone()
    if not periodo:
        conn.close()
        return jsonify({"error": "Periodo no encontrado"}), 404

    detalles = conn.execute(
        """
        SELECT dne.*, e.nombre, e.puesto, e.area
        FROM detalle_nomina_empleados dne
        JOIN empleados e ON e.id = dne.empleado_id
        WHERE dne.periodo_id = ?
        ORDER BY e.area, e.nombre
        """,
        (id,),
    ).fetchall()
    conn.close()

    return jsonify({
        "periodo": {
            "id": periodo["id"],
            "periodo": periodo["periodo"],
            "fecha": periodo["fecha_procesado"],
            "total_salarios": float(periodo["total_salarios"]),
            "total_horas_extra": float(periodo["total_horas_extra"]),
            "total_descuentos": float(periodo["total_descuentos"] or 0.0),
            "total_neto": float(periodo["total_neto"]),
            "num_empleados": periodo["num_empleados"],
            "estado": periodo["estado"],
            "notas": periodo["notas"],
        },
        "detalles": [
            {
                "id": d["id"],
                "empleado_id": d["empleado_id"],
                "nombre": d["nombre"],
                "puesto": d["puesto"],
                "area": d["area"],
                "salario_base": float(d["salario_base"]),
                "horas_extra": float(d["horas_extra"]),
                "monto_horas_extra": float(d["monto_horas_extra"]),
                "descuentos": float(d["descuentos"] or 0.0),
                "total_pagar": float(d["total_pagar"]),
            }
            for d in detalles
        ],
    })


@app.route("/api/nomina/solicitudes/<int:id>/aprobar", methods=["POST"])
@login_required
@role_required("Gerente de producción", "Propietario")
def api_aprobar_horas_extra(id):
    """RN06: Solo el gerente de área (Gerente de producción) o Director General (Propietario) autoriza horas extra."""
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        "UPDATE solicitudes_horas_extra SET estado = 'Aprobada', autorizado_por = ? WHERE id = ?",
        (session.get("user_id"), id),
    )
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "mensaje": "Horas extra autorizadas correctamente (RN06)."})


@app.route("/api/nomina/solicitudes/<int:id>/rechazar", methods=["POST"])
@login_required
@role_required("Gerente de producción", "Propietario")
def api_rechazar_horas_extra(id):
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        "UPDATE solicitudes_horas_extra SET estado = 'Rechazada', autorizado_por = ? WHERE id = ?",
        (session.get("user_id"), id),
    )
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "mensaje": "Solicitud de horas extra rechazada."})


@app.route("/api/nomina/solicitudes", methods=["POST"])
@login_required
@role_required("Cajero", "Encargado de sucursal", "Gerente de producción", "Administración/RH", "Propietario")
def api_crear_solicitud_horas_extra():
    data = request.get_json()
    if not data or "horas" not in data:
        return jsonify({"error": "Horas adicionales son obligatorias"}), 400

    rol_actual = canonical_role(session.get("rol"))
    empleado_id = data.get("empleado_id") or session.get("empleado_id")
    if rol_actual == "Cajero" and session.get("empleado_id"):
        empleado_id = session.get("empleado_id")

    if not empleado_id:
        return jsonify({"error": "Empleado es obligatorio"}), 400

    try:
        empleado_id = int(empleado_id)
        horas = float(data["horas"])
        if horas <= 0:
            return jsonify({"error": "Las horas deben ser mayores a 0"}), 400
    except (ValueError, TypeError):
        return jsonify({"error": "Formato no válido"}), 400

    motivo = (data.get("motivo") or "Turno extendido").strip()

    conn = get_db()
    cur = conn.cursor()
    emp = cur.execute("SELECT id, tarifa_hora_extra FROM empleados WHERE id = ?", (empleado_id,)).fetchone()
    if not emp:
        conn.close()
        return jsonify({"error": "Empleado no encontrado"}), 404

    tarifa = float(emp["tarifa_hora_extra"] or 120.0)
    monto = round(horas * tarifa, 2)

    cur.execute(
        "INSERT INTO solicitudes_horas_extra (empleado_id, horas, monto, motivo, estado) VALUES (?, ?, ?, ?, 'Pendiente')",
        (empleado_id, horas, monto, motivo),
    )
    sol_id = cur.lastrowid
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "solicitud_id": sol_id, "monto": monto})


with app.app_context():
    init_db()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)
