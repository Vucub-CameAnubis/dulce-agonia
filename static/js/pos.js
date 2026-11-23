let carrito = [];

function agregarAlCarrito(id, nombre, precio) {
  const existente = carrito.find(item => item.id === id);
  if (existente) {
    existente.cantidad += 1;
  } else {
    carrito.push({ id, nombre, precio, cantidad: 1 });
  }
  renderCarrito();
}

function cambiarCantidad(id, delta) {
  const item = carrito.find(i => i.id === id);
  if (!item) return;
  item.cantidad += delta;
  if (item.cantidad <= 0) {
    carrito = carrito.filter(i => i.id !== id);
  }
  renderCarrito();
}

function vaciarCarrito() {
  carrito = [];
  document.getElementById('montoRecibido').value = '';
  renderCarrito();
}

function renderCarrito() {
  const contenedor = document.getElementById('listaCarrito');
  if (carrito.length === 0) {
    contenedor.innerHTML = `<p style="text-align:center; color: var(--text-muted); font-size: 13px; padding: 48px 0;">Haz clic en un producto para agregarlo al ticket.</p>`;
    document.getElementById('posSubtotal').textContent = '$0.00';
    document.getElementById('posTotal').textContent = '$0.00';
    calcularCambio();
    return;
  }

  let total = 0;
  contenedor.innerHTML = carrito.map(item => {
    const subtotal = item.precio * item.cantidad;
    total += subtotal;
    return `
      <div style="display:flex; justify-content:space-between; align-items:center; padding: 10px 0; border-bottom: 1px solid var(--border-color);">
        <div>
          <div style="font-size: 13px; font-weight: 600;">${item.nombre}</div>
          <div style="font-size: 11px; color: var(--text-muted);">$${item.precio.toFixed(2)} c/u</div>
        </div>
        <div style="display:flex; align-items:center; gap: 8px;">
          <button type="button" onclick="cambiarCantidad(${item.id}, -1)" class="btn btn-outline" style="padding: 2px 8px;">-</button>
          <strong style="font-size: 13px; min-width: 18px; text-align:center;">${item.cantidad}</strong>
          <button type="button" onclick="cambiarCantidad(${item.id}, 1)" class="btn btn-outline" style="padding: 2px 8px;">+</button>
          <strong style="font-size: 13px; min-width: 62px; text-align:right;">$${subtotal.toFixed(2)}</strong>
        </div>
      </div>
    `;
  }).join('');

  document.getElementById('posSubtotal').textContent = `$${total.toFixed(2)}`;
  document.getElementById('posTotal').textContent = `$${total.toFixed(2)}`;
  calcularCambio();
}

function calcularCambio() {
  const metodo = document.getElementById('metodoPago').value;
  const bloqueEfectivo = document.getElementById('bloqueEfectivo');
  bloqueEfectivo.style.display = metodo === 'Efectivo' ? 'grid' : 'none';

  const total = carrito.reduce((acc, i) => acc + i.precio * i.cantidad, 0);
  const recibido = parseFloat(document.getElementById('montoRecibido').value) || 0;
  const cambio = Math.max(0, recibido - total);
  document.getElementById('montoCambio').value = `$${cambio.toFixed(2)}`;
}

async function procesarVenta() {
  if (carrito.length === 0) {
    alert('Agrega al menos un producto al ticket.');
    return;
  }

  const total = carrito.reduce((acc, i) => acc + i.precio * i.cantidad, 0);
  const metodo = document.getElementById('metodoPago').value;
  const recibido = parseFloat(document.getElementById('montoRecibido').value) || 0;

  if (metodo === 'Efectivo' && recibido < total) {
    alert('El monto recibido en efectivo es menor al total a cobrar.');
    return;
  }

  const payload = {
    sucursal_id: parseInt(document.getElementById('sucursalPOS').value),
    metodo_pago: metodo,
    items: carrito,
    total: total
  };

  const resp = await fetch('/api/ventas', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload)
  });

  if (resp.ok) {
    alert('Venta registrada correctamente.');
    window.location.reload();
  }
}

function abrirModalCorte() {
  document.getElementById('modalCorte').style.display = 'grid';
}

function cerrarModalCorte() {
  document.getElementById('modalCorte').style.display = 'none';
}

async function guardarCorteCaja() {
  const contado = parseFloat(document.getElementById('efectivoContado').value);
  if (isNaN(contado)) {
    alert('Ingresa el monto contado en caja.');
    return;
  }
  const resp = await fetch('/api/corte-caja', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      sucursal_id: parseInt(document.getElementById('sucursalPOS').value),
      efectivo_contado: contado
    })
  });
  const data = await resp.json();
  if (resp.ok) {
    alert(`Corte registrado. Diferencia: $${data.diferencia.toFixed(2)}`);
    cerrarModalCorte();
  }
}

document.querySelectorAll('.filter-cat').forEach(btn => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('.filter-cat').forEach(b => b.className = 'btn btn-outline filter-cat');
    btn.className = 'btn btn-primary filter-cat';
    const cat = btn.dataset.cat;
    document.querySelectorAll('.producto-item').forEach(card => {
      card.style.display = (cat === 'todos' || card.dataset.categoria === cat) ? 'block' : 'none';
    });
  });
});