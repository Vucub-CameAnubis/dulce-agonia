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
    sucursal_id = request.args.get("sucursal_id", 1, type=int)
    conn = get_db()

    # Catálogo de sucursales
    sucursales = conn.execute("SELECT id, nombre FROM sucursales ORDER BY id").fetchall()

    # Productos disponibles
    productos = conn.execute("SELECT * FROM productos ORDER BY categoria, nombre").fetchall()

    # Consultar último corte de caja de esta sucursal para delimitar el turno
    ultimo_corte = conn.execute(
        "SELECT creado_en, fondo_inicial FROM cortes_caja WHERE sucursal_id = ? ORDER BY id DESC LIMIT 1",
        (sucursal_id,),
    ).fetchone()

    if ultimo_corte:
        condicion_turno = "v.sucursal_id = ? AND v.creado_en > ?"
        params_turno = (sucursal_id, ultimo_corte["creado_en"])
        fondo_caja = float(ultimo_corte["fondo_inicial"])
    else:
        condicion_turno = "v.sucursal_id = ? AND date(v.creado_en, 'localtime') = date('now', 'localtime')"
        params_turno = (sucursal_id,)
        fondo_caja = 1500.00

    ventas_rows = conn.execute(
        """
        SELECT v.id, strftime('%H:%M', datetime(v.creado_en, 'localtime')) AS hora, s.nombre AS sucursal,
               v.metodo_pago, v.piezas_totales AS piezas, v.total
        FROM ventas v
        JOIN sucursales s ON s.id = v.sucursal_id
        WHERE v.sucursal_id = ?
        ORDER BY v.id DESC LIMIT 15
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
        productos=productos,
        ventas_recientes=ventas_rows,
        turno=turno,
    )


@app.route("/api/ventas", methods=["POST"])
def api_registrar_venta():
    data = request.get_json()
    if not data:
        return jsonify({"error": "Petición inválida o cuerpo vacío"}), 400

    items = data.get("items", [])
    if not items:
        return jsonify({"error": "El carrito está vacío"}), 400

    sucursal_id = data.get("sucursal_id")
    metodo_pago = data.get("metodo_pago", "Efectivo")

    if not sucursal_id:
        return jsonify({"error": "Sucursal no especificada"}), 400

    conn = get_db()
    cur = conn.cursor()

    try:
        # Validación de existencia de sucursal
        sucursal = cur.execute(
            "SELECT id FROM sucursales WHERE id = ?", (sucursal_id,)
        ).fetchone()
        if not sucursal:
            conn.close()
            return jsonify({"error": "Sucursal no válida"}), 404

        total_calculado = 0.0
        piezas_totales = 0
        items_procesados = []

        # Validar productos y existencias desde la base de datos
        for item in items:
            prod_id = item.get("id")
            cant = int(item.get("cantidad", 0))

            if cant <= 0:
                conn.close()
                return jsonify({"error": f"Cantidad no válida para producto ID {prod_id}"}), 400

            prod = cur.execute(
                "SELECT id, nombre, precio, stock FROM productos WHERE id = ?",
                (prod_id,),
            ).fetchone()

            if not prod:
                conn.close()
                return jsonify({"error": f"El producto con ID {prod_id} no existe"}), 404

            if prod["stock"] < cant:
                conn.close()
                return jsonify({
                    "error": f"Stock insuficiente para '{prod['nombre']}'. Disponible: {prod['stock']}, Solicitado: {cant}"
                }), 400

            precio_unitario = float(prod["precio"])
            subtotal = precio_unitario * cant
            total_calculado += subtotal
            piezas_totales += cant

            items_procesados.append({
                "id": prod["id"],
                "precio": precio_unitario,
                "cantidad": cant,
            })

        # Insertar registro de venta
        cur.execute(
            "INSERT INTO ventas (sucursal_id, metodo_pago, total, piezas_totales) VALUES (?, ?, ?, ?)",
            (sucursal_id, metodo_pago, round(total_calculado, 2), piezas_totales),
        )
        venta_id = cur.lastrowid

        # Insertar detalle de venta y descontar stock
        for item in items_procesados:
            cur.execute(
                "INSERT INTO detalle_ventas (venta_id, producto_id, cantidad, precio_unitario) VALUES (?, ?, ?, ?)",
                (venta_id, item["id"], item["cantidad"], item["precio"]),
            )
            cur.execute(
                "UPDATE productos SET stock = stock - ? WHERE id = ?",
                (item["cantidad"], item["id"]),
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


@app.route("/api/corte-caja", methods=["POST"])
def api_corte_caja():
    data = request.get_json()
    if not data or "efectivo_contado" not in data or "sucursal_id" not in data:
        return jsonify({"error": "Datos incompletos para el corte de caja"}), 400

    try:
        contado = float(data["efectivo_contado"])
        sucursal_id = int(data["sucursal_id"])
    except (ValueError, TypeError):
        return jsonify({"error": "Formato numérico no válido"}), 400

    conn = get_db()
    try:
        ultimo_corte = conn.execute(
            "SELECT creado_en, fondo_inicial FROM cortes_caja WHERE sucursal_id = ? ORDER BY id DESC LIMIT 1",
            (sucursal_id,),
        ).fetchone()

        if ultimo_corte:
            efectivo_ventas = conn.execute(
                """
                SELECT COALESCE(SUM(total), 0) FROM ventas
                WHERE sucursal_id = ? AND creado_en > ? AND metodo_pago = 'Efectivo'
                """,
                (sucursal_id, ultimo_corte["creado_en"]),
            ).fetchone()[0]
            fondo_inicial = float(ultimo_corte["fondo_inicial"])
        else:
            efectivo_ventas = conn.execute(
                """
                SELECT COALESCE(SUM(total), 0) FROM ventas
                WHERE sucursal_id = ? AND date(creado_en, 'localtime') = date('now', 'localtime') AND metodo_pago = 'Efectivo'
                """,
                (sucursal_id,),
            ).fetchone()[0]
            fondo_inicial = 1500.00

        esperado = fondo_inicial + float(efectivo_ventas)
        diferencia = contado - esperado

        conn.execute(
            "INSERT INTO cortes_caja (sucursal_id, fondo_inicial, efectivo_esperado, efectivo_contado, diferencia) VALUES (?, ?, ?, ?, ?)",
            (sucursal_id, fondo_inicial, round(esperado, 2), round(contado, 2), round(diferencia, 2)),
        )
        conn.commit()
        conn.close()

        return jsonify({
            "ok": True,
            "esperado": round(esperado, 2),
            "contado": round(contado, 2),
            "diferencia": round(diferencia, 2),
        })
    except Exception as e:
        conn.rollback()
        conn.close()
        return jsonify({"error": f"Error al registrar corte de caja: {str(e)}"}), 500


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