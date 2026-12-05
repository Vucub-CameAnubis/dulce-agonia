CREATE TABLE IF NOT EXISTS franquicias (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    franquiciatario TEXT NOT NULL,
    contrato TEXT,
    estado TEXT NOT NULL DEFAULT 'En trámite',
    firmado_propietario INTEGER NOT NULL DEFAULT 0,
    creado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS registro_marca (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nombre_marca TEXT NOT NULL DEFAULT 'Dulce Agonía',
    numero_registro TEXT DEFAULT 'IMPI-2026-041892',
    estatus TEXT NOT NULL DEFAULT 'Registrada',
    especificacion_estrella TEXT DEFAULT 'Cuernos rellenos de higo y chocolate bajo receta estándar certificada por Gerencia de Producción.',
    actualizado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS sucursales (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nombre TEXT NOT NULL,
    direccion TEXT NOT NULL,
    piezas_semana INTEGER DEFAULT 0,
    ventas_semana REAL DEFAULT 0,
    crecimiento REAL DEFAULT 0,
    meta_porcentaje INTEGER DEFAULT 0,
    latitud REAL,
    longitud REAL,
    distancia_planta_km REAL DEFAULT 0.0,
    ruta_distribucion TEXT DEFAULT 'Ruta Oriente',
    franquicia_id INTEGER,
    estado TEXT NOT NULL DEFAULT 'Activa',
    FOREIGN KEY (franquicia_id) REFERENCES franquicias(id)
);

CREATE TABLE IF NOT EXISTS productos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nombre TEXT NOT NULL,
    categoria TEXT NOT NULL,
    precio REAL NOT NULL,
    stock INTEGER NOT NULL DEFAULT 0,
    especificaciones TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS ventas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sucursal_id INTEGER NOT NULL,
    empleado_id INTEGER,
    metodo_pago TEXT NOT NULL,
    total REAL NOT NULL,
    piezas_totales INTEGER NOT NULL,
    corte_id INTEGER,
    nota_correccion TEXT,
    creado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (sucursal_id) REFERENCES sucursales(id),
    FOREIGN KEY (empleado_id) REFERENCES empleados(id),
    FOREIGN KEY (corte_id) REFERENCES cortes_caja(id)
);

CREATE TABLE IF NOT EXISTS detalle_ventas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    venta_id INTEGER NOT NULL,
    producto_id INTEGER NOT NULL,
    cantidad INTEGER NOT NULL,
    precio_unitario REAL NOT NULL,
    FOREIGN KEY (venta_id) REFERENCES ventas(id),
    FOREIGN KEY (producto_id) REFERENCES productos(id)
);

CREATE TABLE IF NOT EXISTS cortes_caja (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sucursal_id INTEGER NOT NULL,
    empleado_id INTEGER,
    fondo_inicial REAL NOT NULL DEFAULT 1500.00,
    efectivo_esperado REAL NOT NULL,
    efectivo_contado REAL NOT NULL,
    diferencia REAL NOT NULL,
    requiere_investigacion INTEGER NOT NULL DEFAULT 0,
    creado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (sucursal_id) REFERENCES sucursales(id),
    FOREIGN KEY (empleado_id) REFERENCES empleados(id)
);

CREATE TABLE IF NOT EXISTS insumos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nombre TEXT NOT NULL,
    unidad_medida TEXT NOT NULL DEFAULT 'kg',
    stock_actual REAL NOT NULL DEFAULT 0,
    stock_minimo REAL NOT NULL DEFAULT 10,
    stock_maximo REAL NOT NULL DEFAULT 100,
    costo_unitario REAL NOT NULL DEFAULT 0.0
);

CREATE TABLE IF NOT EXISTS movimientos_insumos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    insumo_id INTEGER NOT NULL,
    tipo TEXT NOT NULL,
    cantidad REAL NOT NULL,
    motivo TEXT,
    usuario_id INTEGER,
    creado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (insumo_id) REFERENCES insumos(id),
    FOREIGN KEY (usuario_id) REFERENCES usuarios(id)
);

CREATE TABLE IF NOT EXISTS recetas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    producto_id INTEGER,
    nombre TEXT NOT NULL,
    categoria TEXT NOT NULL,
    rendimiento_piezas INTEGER NOT NULL DEFAULT 24,
    costo_lote REAL DEFAULT 0.0,
    estado TEXT NOT NULL DEFAULT 'Activa',
    especificaciones TEXT DEFAULT '',
    FOREIGN KEY (producto_id) REFERENCES productos(id)
);

CREATE TABLE IF NOT EXISTS receta_ingredientes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    receta_id INTEGER NOT NULL,
    insumo_id INTEGER NOT NULL,
    cantidad REAL NOT NULL,
    FOREIGN KEY (receta_id) REFERENCES recetas(id) ON DELETE CASCADE,
    FOREIGN KEY (insumo_id) REFERENCES insumos(id)
);

CREATE TABLE IF NOT EXISTS ordenes_produccion (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    receta_id INTEGER NOT NULL,
    lotes INTEGER NOT NULL DEFAULT 1,
    piezas_producidas INTEGER NOT NULL,
    costo_total REAL NOT NULL,
    creado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (receta_id) REFERENCES recetas(id)
);

CREATE TABLE IF NOT EXISTS distribuciones_sucursal (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    orden_produccion_id INTEGER,
    sucursal_id INTEGER NOT NULL,
    producto_id INTEGER NOT NULL,
    piezas INTEGER NOT NULL,
    ruta TEXT DEFAULT 'Ruta Oriente',
    estado TEXT NOT NULL DEFAULT 'Programada',
    creado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (orden_produccion_id) REFERENCES ordenes_produccion(id),
    FOREIGN KEY (sucursal_id) REFERENCES sucursales(id),
    FOREIGN KEY (producto_id) REFERENCES productos(id)
);

CREATE TABLE IF NOT EXISTS usuarios (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    empleado_id INTEGER,
    nombre TEXT NOT NULL,
    email TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    rol TEXT NOT NULL DEFAULT 'Cajero',
    sucursal_id INTEGER,
    creado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (empleado_id) REFERENCES empleados(id),
    FOREIGN KEY (sucursal_id) REFERENCES sucursales(id)
);

CREATE TABLE IF NOT EXISTS empleados (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nombre TEXT NOT NULL,
    puesto TEXT NOT NULL,
    area TEXT NOT NULL,
    sucursal_id INTEGER,
    salario_quincenal REAL NOT NULL DEFAULT 6000.0,
    tarifa_hora_extra REAL NOT NULL DEFAULT 120.0,
    estado TEXT NOT NULL DEFAULT 'Activo',
    creado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (sucursal_id) REFERENCES sucursales(id)
);

CREATE TABLE IF NOT EXISTS asistencias (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    empleado_id INTEGER NOT NULL,
    fecha DATE NOT NULL DEFAULT (DATE('now', 'localtime')),
    hora_entrada TEXT,
    hora_salida TEXT,
    estado TEXT NOT NULL DEFAULT 'Presente',
    horas_extra REAL DEFAULT 0.0,
    FOREIGN KEY (empleado_id) REFERENCES empleados(id)
);

CREATE TABLE IF NOT EXISTS solicitudes_horas_extra (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    empleado_id INTEGER NOT NULL,
    fecha DATE NOT NULL DEFAULT (DATE('now', 'localtime')),
    horas REAL NOT NULL,
    monto REAL NOT NULL,
    motivo TEXT,
    estado TEXT NOT NULL DEFAULT 'Pendiente',
    autorizado_por INTEGER,
    creado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (empleado_id) REFERENCES empleados(id),
    FOREIGN KEY (autorizado_por) REFERENCES usuarios(id)
);

CREATE TABLE IF NOT EXISTS solicitudes_compra (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    insumo_id INTEGER NOT NULL,
    sucursal_id INTEGER,
    empleado_id INTEGER,
    cantidad_solicitada REAL NOT NULL,
    unidad_medida TEXT DEFAULT 'kg',
    motivo TEXT DEFAULT 'Stock mínimo alcanzado',
    estado TEXT DEFAULT 'Pendiente',
    creado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (insumo_id) REFERENCES insumos(id),
    FOREIGN KEY (sucursal_id) REFERENCES sucursales(id),
    FOREIGN KEY (empleado_id) REFERENCES empleados(id)
);

CREATE TABLE IF NOT EXISTS periodos_nomina (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    periodo TEXT NOT NULL,
    fecha_procesado TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    total_salarios REAL NOT NULL,
    total_horas_extra REAL NOT NULL,
    total_descuentos REAL NOT NULL DEFAULT 0.0,
    total_neto REAL NOT NULL,
    num_empleados INTEGER NOT NULL,
    estado TEXT DEFAULT 'Procesada',
    notas TEXT
);

CREATE TABLE IF NOT EXISTS detalle_nomina_empleados (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    periodo_id INTEGER NOT NULL,
    empleado_id INTEGER NOT NULL,
    salario_base REAL NOT NULL,
    horas_extra REAL NOT NULL DEFAULT 0.0,
    monto_horas_extra REAL NOT NULL DEFAULT 0.0,
    descuentos REAL NOT NULL DEFAULT 0.0,
    total_pagar REAL NOT NULL,
    FOREIGN KEY (periodo_id) REFERENCES periodos_nomina(id) ON DELETE CASCADE,
    FOREIGN KEY (empleado_id) REFERENCES empleados(id)
);

-- Vistas de compatibilidad directa con el Diagrama Entidad-Relación y Diccionario del documento oficial
CREATE VIEW IF NOT EXISTS ASISTENCIA AS
SELECT id AS id_asistencia, empleado_id AS id_empleado, fecha, hora_entrada, hora_salida, estado, horas_extra
FROM asistencias;

CREATE VIEW IF NOT EXISTS VENTA AS
SELECT id AS id_venta, sucursal_id AS id_sucursal, empleado_id AS id_empleado, total, piezas_totales, metodo_pago, creado_en AS fecha_hora
FROM ventas;

CREATE VIEW IF NOT EXISTS SOLICITUD_COMPRA AS
SELECT id AS id_solicitud, insumo_id AS id_insumo, sucursal_id AS id_sucursal,
       empleado_id AS id_empleado, cantidad_solicitada, estado, creado_en AS fecha
FROM solicitudes_compra;

CREATE VIEW IF NOT EXISTS FRANQUICIA AS
SELECT id AS id_franquicia, franquiciatario, contrato, estado, firmado_propietario
FROM franquicias;
