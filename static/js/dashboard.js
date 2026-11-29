const $ = (id) => document.getElementById(id);

function formatNumber(value) {
  return new Intl.NumberFormat('es-CO').format(value || 0);
}

function formatTime(value) {
  if (!value) return '—';
  const date = new Date(value.includes('T') ? value : value.replace(' ', 'T') + 'Z');
  return Number.isNaN(date.getTime()) ? value : date.toLocaleTimeString('es-CO', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
}

function setPercent(element, count, total) {
  element.textContent = `${total ? ((count / total) * 100).toFixed(1) : '0.0'}% del total`;
}

function statusClass(status) {
  if (status === 'REGISTRADA') return 'registered';
  if (status === 'NO REGISTRADA') return 'unregistered';
  return 'inconclusive';
}

function updateCameraVisual(connected) {
  ['live-stream', 'latest-stream'].forEach(id => {
    const image = $(id);
    if (image) image.style.display = connected ? 'block' : 'none';
  });
  ['live-offline', 'latest-offline'].forEach(id => {
    const placeholder = $(id);
    if (placeholder) placeholder.style.display = connected ? 'none' : 'flex';
  });
  const badge = $('live-badge');
  if (badge) {
    badge.className = `live-badge ${connected ? '' : 'offline'}`;
    badge.innerHTML = `<i></i>${connected ? ' EN VIVO' : ' SIN SEÑAL'}`;
  }
}

function updateSystemStatus(status) {
  updateCameraVisual(Boolean(status && status.camara_conectada));
  const camera = $('camera-status');
  const processor = $('processor-status');
  camera.className = `pill ${status.camara_conectada ? 'success' : 'offline'}`;
  camera.innerHTML = `<i></i>${status.camara_conectada ? 'Cámara conectada' : 'Cámara desconectada'}`;
  processor.className = `pill ${status.procesador_activo ? 'info' : 'offline'}`;
  processor.innerHTML = `<i></i>${status.procesador_activo ? 'Procesador activo' : 'Procesador inactivo'}`;
}

function renderHistory(rows) {
  const body = $('history-body');
  if (!rows.length) {
    body.innerHTML = '<tr><td colspan="6" class="empty">Aún no hay detecciones confirmadas.</td></tr>';
    return;
  }
  body.innerHTML = rows.map(row => `
    <tr>
      <td>${formatTime(row.timestamp)}</td>
      <td><strong>${row.placa || '—'}</strong></td>
      <td><span class="state ${statusClass(row.estado)}">${row.estado}</span></td>
      <td>${row.confianza_ocr == null ? '—' : `${(row.confianza_ocr * 100).toFixed(1)}%`}</td>
      <td>${row.latencia_ms == null ? '—' : `${Math.round(row.latencia_ms)} ms`}</td>
      <td><a class="detail-link" href="#history">Ver detalle ↗</a></td>
    </tr>`).join('');
}

async function updateDashboard() {
  try {
    const response = await fetch('/api/dashboard', { cache: 'no-store' });
    if (!response.ok) throw new Error('No se pudo consultar el dashboard');
    const data = await response.json();
    updateSystemStatus(data.estado_sistema || {});
    const total = data.resumen.total;
    $('processed').textContent = formatNumber(total);
    $('registered').textContent = formatNumber(data.resumen.registradas);
    $('unregistered').textContent = formatNumber(data.resumen.no_registradas);
    $('inconclusive').textContent = formatNumber(data.resumen.no_concluyentes);
    $('latency').textContent = Math.round(data.resumen.latencia_promedio);
    $('latency-big').textContent = Math.round(data.resumen.latencia_promedio);
    $('pending').textContent = `${formatNumber(data.resumen.no_concluyentes)} lecturas`;
    setPercent($('registered-detail'), data.resumen.registradas, total);
    setPercent($('unregistered-detail'), data.resumen.no_registradas, total);
    setPercent($('inconclusive-detail'), data.resumen.no_concluyentes, total);

    if (data.ultima) {
      $('last-time').textContent = `Hace ${data.ultima.ago_segundos} segundos`;
      $('last-plate').textContent = data.ultima.placa || '—';
      $('last-status').textContent = data.ultima.estado;
      $('last-status').className = `detection-status ${statusClass(data.ultima.estado)}`;
      $('last-confidence').textContent = data.ultima.confianza_ocr == null ? '—' : `${(data.ultima.confianza_ocr * 100).toFixed(1)}%`;
      $('last-latency').textContent = data.ultima.latencia_ms == null ? '—' : `${Math.round(data.ultima.latencia_ms)} ms`;
    }
    renderHistory(data.historial);
  } catch (error) {
    console.warn(error);
  }
}

function updateClock() {
  const now = new Date();
  $('clock').textContent = now.toLocaleTimeString('es-CO', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  $('today').textContent = now.toLocaleDateString('es-CO', { day: '2-digit', month: 'short', year: 'numeric' });
}

updateClock();
updateDashboard();
setInterval(updateClock, 1000);
setInterval(updateDashboard, 3000);
