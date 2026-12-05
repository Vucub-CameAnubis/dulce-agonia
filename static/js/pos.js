let carrito = [];

function agregarAlCarrito(id, nombre, precio, stockMaximo) {
  const stock = typeof stockMaximo === 'number' ? stockMaximo : 9999;
  if (stock <= 0) {
    alert(`El producto "${nombre}" está agotado.`);
    return;
  }

  const existente = carrito.find(item => item.id === id);
  if (existente) {
    if (existente.cantidad >= stock) {
      alert(`No puedes agregar más piezas de "${nombre}". Stock disponible: ${stock}`);
      return;
    }
    existente.cantidad += 1;
  } else {
    carrito.push({ id, nombre, precio, cantidad: 1, stockMaximo: stock });
  }
  renderCarrito();
}

function cambiarCantidad(id, delta) {
  const item = carrito.find(i => i.id === id);
  if (!item) return;

  if (delta > 0 && item.cantidad >= item.stockMaximo) {
    alert(`No puedes agregar más piezas de "${item.nombre}". Stock disponible: ${item.stockMaximo}`);
    return;
  }

  item.cantidad += delta;
  if (item.cantidad <= 0) {
    carrito = carrito.filter(i => i.id !== id);
  }
  renderCarrito();
}

function vaciarCarrito() {
  carrito = [];
  const montoInput = document.getElementById('montoRecibido');
  if (montoInput) montoInput.value = '';
  renderCarrito();
}

function renderCarrito() {
  const contenedor = document.getElementById('listaCarrito');
  if (!contenedor) return;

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
  const metodoElem = document.getElementById('metodoPago');
  const bloqueEfectivo = document.getElementById('bloqueEfectivo');
  if (!metodoElem || !bloqueEfectivo) return;

  const metodo = metodoElem.value;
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

  const empleadoElem = document.getElementById('selectEmpleadoPOS');
  const id_empleado = empleadoElem && empleadoElem.value ? parseInt(empleadoElem.value) : null;

  const payload = {
    sucursal_id: parseInt(document.getElementById('sucursalPOS').value),
    id_empleado: id_empleado,
    metodo_pago: metodo,
    items: carrito.map(i => ({ id: i.id, cantidad: i.cantidad })),
  };

  try {
    const resp = await fetch('/api/ventas', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });

    const resData = await resp.json();
    if (resp.ok) {
      alert(`¡Venta registrada con éxito!\nFolio: #${String(resData.venta_id).padStart(4, '0')}\nTotal cobrado: $${resData.total.toFixed(2)}\nPiezas: ${resData.piezas}`);
      window.location.reload();
    } else {
      alert(`Error al registrar la venta:\n${resData.error || 'Ocurrió un error inesperado'}`);
    }
  } catch (err) {
    alert(`Error de conexión con el servidor: ${err.message}`);
  }
}

function abrirModalCorte() {
  const modal = document.getElementById('modalCorte');
  if (modal) modal.style.display = 'grid';
}

function cerrarModalCorte() {
  const modal = document.getElementById('modalCorte');
  if (modal) modal.style.display = 'none';
}

async function guardarCorteCaja() {
  const contadoInput = document.getElementById('efectivoContado');
  const contado = parseFloat(contadoInput.value);

  if (isNaN(contado) || contado < 0) {
    alert('Ingresa un monto válido de efectivo contado en caja.');
    return;
  }

  try {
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
      const signo = data.diferencia >= 0 ? '+' : '';
      const avisoInv = data.requiere_investigacion
        ? '\n\n⚠️ AVISO (RN03): Existe diferencia en el arqueo. Se registró para investigación.'
        : '\n\n✓ Caja cuadrada. Las ventas del turno quedaron bloqueadas (RNF08).';
      alert(`Corte de caja #${data.corte_id} registrado con éxito.\n` +
            `Esperado en sistema: $${data.esperado.toFixed(2)}\n` +
            `Contado en físico:  $${data.contado.toFixed(2)}\n` +
            `Diferencia:         ${signo}$${data.diferencia.toFixed(2)}${avisoInv}`);
      cerrarModalCorte();
      window.location.reload();
    } else {
      alert(`Error en corte de caja:\n${data.error || 'Ocurrió un error inesperado'}`);
    }
  } catch (err) {
    alert(`Error de conexión con el servidor: ${err.message}`);
  }
}

function abrirModalCorregirVenta(id, total, metodo) {
  document.getElementById('corrVentaId').value = id;
  document.getElementById('corrVentaFolio').textContent = `#${String(id).padStart(4, '0')}`;
  document.getElementById('corrVentaTotal').value = Number(total).toFixed(2);
  document.getElementById('corrVentaMetodo').value = metodo || 'Efectivo';
  document.getElementById('corrVentaMotivo').value = '';
  document.getElementById('modalCorregirVenta').style.display = 'grid';
}

function cerrarModalCorregirVenta() {
  const m = document.getElementById('modalCorregirVenta');
  if (m) m.style.display = 'none';
}

async function guardarCorreccionVenta(e) {
  e.preventDefault();
  const id = document.getElementById('corrVentaId').value;
  const total = parseFloat(document.getElementById('corrVentaTotal').value);
  const metodo_pago = document.getElementById('corrVentaMetodo').value;
  const motivo = document.getElementById('corrVentaMotivo').value.trim();

  try {
    const resp = await fetch(`/api/ventas/${id}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ total, metodo_pago, motivo })
    });
    const data = await resp.json();
    if (resp.ok) {
      alert(`Venta #${String(id).padStart(4, '0')} corregida correctamente.\n${data.nota}`);
      window.location.reload();
    } else {
      alert(`Error: ${data.error || 'No se pudo corregir la venta'}`);
    }
  } catch (err) {
    alert(`Error de conexión: ${err.message}`);
  }
}

// Selector de sucursal en POS: actualiza la vista con la sucursal seleccionada
document.addEventListener('DOMContentLoaded', () => {
  const selectSucursal = document.getElementById('sucursalPOS');
  if (selectSucursal) {
    selectSucursal.addEventListener('change', (e) => {
      window.location.href = `/ventas?sucursal_id=${e.target.value}`;
    });
  }

  // Filtros de categoría de producto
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
});
