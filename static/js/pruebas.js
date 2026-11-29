const $ = (id) => document.getElementById(id);

function formatTime(value) {
  if (!value) return '—';
  const date = new Date(value.replace(' ', 'T') + 'Z');
  return Number.isNaN(date.getTime()) ? value : date.toLocaleTimeString('es-CO', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
}

function formatMs(value) {
  return value == null ? '—' : `${Math.round(value)} ms`;
}

function decisionClass(value) {
  if (value === 'REGISTRADA') return 'registered';
  if (value === 'NO REGISTRADA') return 'unregistered';
  return 'inconclusive';
}

function evidenceLink(url, label) {
  return url ? `<a class="evidence-link" href="${url}" target="_blank">${label}</a>` : '<span class="evidence-link disabled">—</span>';
}

function renderCases(cases) {
  $('cases-count').textContent = cases.length;
  if (!cases.length) {
    $('cases-body').innerHTML = '<tr><td colspan="9" class="empty">Aún no hay casos guardados.</td></tr>';
    return;
  }
  $('cases-body').innerHTML = cases.map(caso => `
    <tr>
      <td><strong>${caso.id_caso}</strong></td>
      <td>${formatTime(caso.timestamp)}</td>
      <td><strong>${caso.texto_normalizado || caso.texto_ocr_crudo || '—'}</strong></td>
      <td><span class="result ${decisionClass(caso.decision)}">${caso.decision}</span></td>
      <td>${caso.confianza_ocr == null ? '—' : `${(caso.confianza_ocr * 100).toFixed(1)}%`}</td>
      <td>${formatMs(caso.t_total_ms)}</td>
      <td><span class="consensus-ok">✓ 5/5 frames</span></td>
      <td>${evidenceLink(caso.evidencia_original, '2 archivos')}</td>
      <td><a class="case-action" href="${caso.evidencia_original || '#'}" target="_blank">Ver caso ↗</a></td>
    </tr>`).join('');
}

function updateSteps(state) {
  const steps = document.querySelectorAll('.step');
  steps.forEach(step => step.classList.remove('active', 'complete'));
  if (state === 'EVALUANDO') {
    steps[0].classList.add('complete');
    steps[1].classList.add('active');
  } else if (state === 'BLOQUEADO') {
    steps[0].classList.add('complete');
    steps[1].classList.add('complete');
    steps[2].classList.add('active');
  } else {
    steps[0].classList.add('active');
  }
}

function updateEvaluation(data) {
  const active = data.activo;
  const state = data.estado || 'ESPERANDO';
  const system = data.estado_sistema || {};
  const camera = $('camera-status');
  const processor = $('processor-status');
  camera.className = `pill ${system.camara_conectada ? 'success' : 'offline'}`;
  camera.innerHTML = `<i></i>${system.camara_conectada ? 'Cámara conectada' : 'Cámara desconectada'}`;
  processor.className = `pill ${system.procesador_activo ? 'info' : 'offline'}`;
  processor.innerHTML = `<i></i>${system.procesador_activo ? 'Procesador activo' : 'Procesador inactivo'}`;
  const connected = Boolean(system.camara_conectada);
  const fieldImage = $('field-stream');
  const fieldPlaceholder = $('field-offline');
  fieldImage.style.display = connected ? 'block' : 'none';
  fieldPlaceholder.style.display = connected ? 'none' : 'flex';
  $('toggle-button').textContent = active ? 'Ⅱ Pausar modo pruebas' : '▶ Activar modo pruebas';
  $('toggle-button').classList.toggle('active', active);
  $('mode-badge').textContent = connected ? (active ? '● EN VIVO' : '● PAUSADO') : '● SIN SEÑAL';
  $('mode-badge').className = `mode-badge ${connected ? (active ? 'live' : 'paused') : 'signal'}`;
  $('stream-state').textContent = connected ? (active ? 'Mantén el vehículo dentro del área de lectura' : 'Activa el modo pruebas para comenzar') : 'Sin conexión con la ESP32-CAM';
  $('evaluation-label').textContent = active ? state : 'Modo de pruebas detenido';
  $('candidate-plate').textContent = data.ultimo_caso?.placa || '—';
  $('candidate-confidence').textContent = data.ultimo_caso?.confianza == null ? '—' : `${(data.ultimo_caso.confianza * 100).toFixed(1)}%`;
  $('confidence-bar').style.width = data.ultimo_caso?.confianza ? `${data.ultimo_caso.confianza * 100}%` : '0%';
  $('consensus-count').textContent = state === 'EVALUANDO' ? 'En curso' : '0/5 frames';
  $('consensus-bar').style.width = state === 'EVALUANDO' ? '60%' : state === 'BLOQUEADO' ? '100%' : '0%';
  $('evaluation-hint').textContent = state === 'BLOQUEADO' ? 'Caso guardado. Retira el vehículo para continuar.' : 'Se requieren 5 lecturas coincidentes para guardar.';
  const last = data.ultimo_caso || {};
  $('time-capture').textContent = formatMs(last.t_captura_ms);
  $('time-transmission').textContent = formatMs(last.t_transmision_ms);
  $('time-detection').textContent = formatMs(last.t_deteccion_ms);
  $('time-ocr').textContent = formatMs(last.t_ocr_ms);
  $('time-total').textContent = formatMs(last.t_total_ms);
  updateSteps(state);
}

async function updatePruebas() {
  try {
    const response = await fetch('/api/pruebas', { cache: 'no-store' });
    if (!response.ok) throw new Error('No se pudo consultar el estado de pruebas');
    const data = await response.json();
    updateEvaluation(data);
    renderCases(data.casos || []);
    $('updated-label').textContent = `Actualizado ${new Date().toLocaleTimeString('es-CO')}`;
  } catch (error) {
    console.warn(error);
  }
}

$('toggle-button').addEventListener('click', async () => {
  $('toggle-button').disabled = true;
  try {
    await fetch('/pruebas/toggle', { method: 'POST' });
    await updatePruebas();
  } finally {
    $('toggle-button').disabled = false;
  }
});

function updateClock() {
  const now = new Date();
  $('clock').textContent = now.toLocaleTimeString('es-CO', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  $('today').textContent = now.toLocaleDateString('es-CO', { day: '2-digit', month: 'short', year: 'numeric' });
}

updateClock();
updatePruebas();
setInterval(updateClock, 1000);
setInterval(updatePruebas, 1000);
