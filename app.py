import sqlite3
from datetime import datetime
from flask import Flask, render_template, request, jsonify

app = Flask(__name__)
DB_PATH = "dulce_agonia.db"


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_db()
    with open("database.sql", "r", encoding="utf-8") as f:
        conn.executescript(f.read())

    # Datos semilla iniciales si la BD está vacía
    if conn.execute("SELECT COUNT(*) FROM sucursales").fetchone()[0] == 0:
        conn.executemany(
            "INSERT INTO sucursales (nombre, direccion, piezas_semana, ventas_semana, crecimiento, meta_porcentaje) VALUES (?, ?, ?, ?, ?, ?)",
            [
                ("Centro", "Av. Principal 124", 3820, 28460, 14.2, 94),
                ("Las Flores", "Calle Azucena 48", 3510, 26180, 11.8, 87),
                ("San Miguel", "Blvd. Oriente 207", 3190, 23720, 9.4, 79),
                ("La Alameda", "Paseo del Lago 61", 2950, 21940, 7.1, 73),
            ],
        )

    if conn.execute("SELECT COUNT(*) FROM productos").fetchone()[0] == 0:
        conn.executemany(
            "INSERT INTO productos (nombre, categoria, precio, stock) VALUES (?, ?, ?, ?)",
            [
                ("Cuerno relleno de higo", "Pan dulce", 28.00, 45),
                ("Cuerno de chocolate", "Pan dulce", 26.00, 38),
                ("Concha tradicional", "Pan dulce", 16.00, 80),
                ("Bolillo artesanal", "Pan blanco", 6.50, 120),
                ("Telera rústica", "Pan blanco", 7.00, 95),
                ("Rebanada pastel tres leches", "Repostería", 48.00, 24),
                ("Rol de canela glaseado", "Pan dulce", 24.00, 30),
                ("Baguette masa madre", "Pan blanco", 32.00, 20),
            ],
        )

    if conn.execute("SELECT COUNT(*) FROM ventas").fetchone()[0] == 0:
        conn.executemany(
            "INSERT INTO ventas (sucursal_id, metodo_pago, total, piezas_totales) VALUES (?, ?, ?, ?)",
            [
                (1, "Efectivo", 184.00, 8),
                (1, "Tarjeta", 312.00, 12),
                (2, "Efectivo", 96.00, 5),
            ],
        )
    conn.commit()
    conn.close()


def get_sucursales_list(conn):
    rows = conn.execute("SELECT * FROM sucursales").fetchall()
    return [
        {
            "id": r["id"],
            "nombre": r["nombre"],
            "direccion": r["direccion"],
            "piezas": r["piezas_semana"],
            "ventas": int(r["ventas_semana"]),
            "crecimiento": r["crecimiento"],
            "meta": r["meta_porcentaje"],
        }
        for r in rows
    ]


@app.route("/")
@app.route("/login")
def login():
    return render_template("login.html")


@app.route("/resumen")
def resumen():
    conn = get_db()
    sucursales = get_sucursales_list(conn)
    extra = conn.execute("SELECT COALESCE(SUM(total), 0) FROM ventas").fetchone()[0]
    conn.close()
    return render_template(
        "resumen.html",
        kpis={"ventas_totales": 100300 + extra},
        sucursales=sucursales,
    )


@app.route("/ventas")
def ventas_pos():
    conn = get_db()
    productos = conn.execute("SELECT * FROM productos").fetchall()
    ventas_rows = conn.execute(
        """
        SELECT v.id, strftime('%H:%M', v.creado_en) AS hora, s.nombre AS sucursal,
               v.metodo_pago, v.piezas_totales AS piezas, v.total
        FROM ventas v
        JOIN sucursales s ON s.id = v.sucursal_id
        ORDER BY v.id DESC LIMIT 15
        """
    ).fetchall()

    efectivo = conn.execute(
        "SELECT COALESCE(SUM(total), 0) FROM ventas WHERE metodo_pago = 'Efectivo'"
    ).fetchone()[0]
    tarjeta = conn.execute(
        "SELECT COALESCE(SUM(total), 0) FROM ventas WHERE metodo_pago != 'Efectivo'"
    ).fetchone()[0]
    tickets = conn.execute("SELECT COUNT(*) FROM ventas").fetchone()[0]
    conn.close()

    total_ventas = efectivo + tarjeta
    turno = {
        "total_ventas": total_ventas,
        "efectivo_caja": 1500.00 + efectivo,
        "tarjeta_caja": tarjeta,
        "num_tickets": tickets,
        "ticket_promedio": (total_ventas / tickets) if tickets else 0.0,
    }
    return render_template(
        "ventas_pos.html",
        productos=productos,
        ventas_recientes=ventas_rows,
        turno=turno,
    )


@app.route("/api/ventas", methods=["POST"])
def api_registrar_venta():
    data = request.get_json()
    items = data.get("items", [])
    if not items:
        return jsonify({"error": "Carrito vacío"}), 400

    piezas = sum(i["cantidad"] for i in items)
    total = float(data["total"])

    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO ventas (sucursal_id, metodo_pago, total, piezas_totales) VALUES (?, ?, ?, ?)",
        (data["sucursal_id"], data["metodo_pago"], total, piezas),
    )
    venta_id = cur.lastrowid

    for item in items:
        cur.execute(
            "INSERT INTO detalle_ventas (venta_id, producto_id, cantidad, precio_unitario) VALUES (?, ?, ?, ?)",
            (venta_id, item["id"], item["cantidad"], item["precio"]),
        )
        cur.execute(
            "UPDATE productos SET stock = MAX(0, stock - ?) WHERE id = ?",
            (item["cantidad"], item["id"]),
        )

    conn.commit()
    conn.close()
    return jsonify({"ok": True, "venta_id": venta_id})


@app.route("/api/corte-caja", methods=["POST"])
def api_corte_caja():
    data = request.get_json()
    contado = float(data["efectivo_contado"])

    conn = get_db()
    efectivo = conn.execute(
        "SELECT COALESCE(SUM(total), 0) FROM ventas WHERE metodo_pago = 'Efectivo'"
    ).fetchone()[0]
    esperado = 1500.00 + efectivo
    diferencia = contado - esperado

    conn.execute(
        "INSERT INTO cortes_caja (sucursal_id, efectivo_esperado, efectivo_contado, diferencia) VALUES (?, ?, ?, ?)",
        (data["sucursal_id"], esperado, contado, diferencia),
    )
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "diferencia": diferencia})


@app.route("/sucursales")
def sucursales():
    conn = get_db()
    data = get_sucursales_list(conn)
    conn.close()
    return render_template("sucursales.html", sucursales=data)


@app.route("/reportes")
def reportes():
    conn = get_db()
    data = get_sucursales_list(conn)
    conn.close()
    return render_template("reportes.html", sucursales=data)


@app.route("/recetas")
def recetas():
    lista = [
        {"nombre": "Cuerno relleno de higo", "categoria": "Producto estrella", "rendimiento": "24 piezas", "costo_lote": 8.40, "estado": "Activa"},
        {"nombre": "Cuerno de chocolate", "categoria": "Producto estrella", "rendimiento": "24 piezas", "costo_lote": 9.10, "estado": "Activa"},
        {"nombre": "Concha tradicional", "categoria": "Pan dulce", "rendimiento": "30 piezas", "costo_lote": 4.25, "estado": "Activa"},
        {"nombre": "Bolillo artesanal", "categoria": "Pan blanco", "rendimiento": "40 piezas", "costo_lote": 2.18, "estado": "Activa"},
        {"nombre": "Pastel tres leches", "categoria": "Repostería", "rendimiento": "12 porciones", "costo_lote": 142.00, "estado": "Borrador"},
    ]
    return render_template("recetas.html", recetas=lista)


@app.route("/produccion")
def produccion():
    insumos = [
        {"nombre": "Harina de trigo", "actual": 148, "maximo": 200, "porcentaje": 74},
        {"nombre": "Mantequilla", "actual": 42, "maximo": 65, "porcentaje": 65},
        {"nombre": "Chocolate", "actual": 18, "maximo": 35, "porcentaje": 51},
        {"nombre": "Higo", "actual": 8, "maximo": 24, "porcentaje": 33},
        {"nombre": "Levadura", "actual": 11, "maximo": 14, "porcentaje": 79},
    ]
    return render_template("produccion.html", insumos=insumos)


@app.route("/personal")
def personal():
    empleados = [
        {"iniciales": "LT", "nombre": "Lucía Torres", "puesto": "Encargada", "area": "Centro", "entrada": "08:01", "estado": "Presente"},
        {"iniciales": "MR", "nombre": "Mario Reyes", "puesto": "Vendedor", "area": "Las Flores", "entrada": "08:12", "estado": "Retardo"},
        {"iniciales": "EC", "nombre": "Elena Cruz", "puesto": "Panadera", "area": "Producción", "entrada": "05:58", "estado": "Presente"},
        {"iniciales": "JL", "nombre": "Jorge Lara", "puesto": "Repostero", "area": "Producción", "entrada": "—", "estado": "Ausente"},
        {"iniciales": "RM", "nombre": "Rosa Méndez", "puesto": "Cajera", "area": "San Miguel", "entrada": "07:55", "estado": "Presente"},
    ]
    return render_template("personal.html", empleados=empleados)


@app.route("/nomina")
def nomina():
    solicitudes = [
        {"iniciales": "EC", "nombre": "Elena Cruz", "area": "Producción", "horas": "4.0", "monto": 520},
        {"iniciales": "JS", "nombre": "Javier Soto", "area": "Distribución", "horas": "3.5", "monto": 420},
        {"iniciales": "ML", "nombre": "Marta León", "area": "Las Flores", "horas": "3.0", "monto": 360},
        {"iniciales": "RD", "nombre": "Raúl Díaz", "area": "Producción", "horas": "2.0", "monto": 260},
    ]
    return render_template("nomina.html", solicitudes=solicitudes)


if __name__ == "__main__":
    init_db()
    app.run(host="0.0.0.0", port=5000, debug=True)