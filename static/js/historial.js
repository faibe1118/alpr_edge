const $ = id => document.getElementById(id);
let records = [];
let activeType = 'todos';

function time(value) {
  if (!value) return '-';
  const date = new Date(value.replace(' ', 'T') + 'Z');
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('es-CO', { dateStyle: 'short', timeStyle: 'short' });
}
function ms(value) { return value == null ? '-' : `${Math.round(value)} ms`; }
function resultClass(value) { return value === 'REGISTRADA' ? 'registered' : value === 'NO REGISTRADA' ? 'unregistered' : 'inconclusive'; }
function typeLabel(value) { return value === 'normal' ? '<span class="type-label normal">NORMAL</span>' : '<span class="type-label test">PRUEBA</span>'; }
function evidence(record) {
  if (!record.imagen) return '<span class="no-evidence">Sin evidencia</span>';
  return `<img class="evidence-thumb" src="${record.imagen}" data-preview="${record.imagen}" alt="Evidencia de ${record.placa || 'detección'}">`;
}
function render() {
  const query = $('history-search').value.trim().toUpperCase();
  const visible = records.filter(record => {
    if (activeType !== 'todos' && record.tipo !== activeType) return false;
    return !query || `${record.placa || ''} ${record.resultado || ''}`.toUpperCase().includes(query);
  });
  $('history-summary').textContent = `${visible.length} registros encontrados`;
  if (!visible.length) {
    $('history-list').innerHTML = '<div class="empty">No hay registros para este filtro.</div>';
    return;
  }
  $('history-list').innerHTML = `<div class="history-row header"><div>FECHA Y HORA</div><div>ORIGEN</div><div>PLACA</div><div>RESULTADO</div><div>CONFIANZA</div><div>LATENCIA</div><div>EVIDENCIA</div></div>` + visible.map(record => `
    <div class="history-row">
      <div class="history-cell history-time">${time(record.timestamp)}</div>
      <div class="history-cell">${typeLabel(record.tipo)}</div>
      <div class="history-cell plate-cell">${record.placa || '-'}</div>
      <div class="history-cell"><span class="result-label ${resultClass(record.resultado)}">${record.resultado || '-'}</span></div>
      <div class="history-cell">${record.confianza == null ? '-' : `${(record.confianza * 100).toFixed(1)}%`}</div>
      <div class="history-cell">${ms(record.latencia)}</div>
      <div class="history-cell row-links">${evidence(record)}${record.recorte ? `<a href="${record.recorte}" target="_blank">Recorte ↗</a>` : ''}</div>
    </div>`).join('');
  document.querySelectorAll('[data-preview]').forEach(image => image.addEventListener('click', () => openModal(image.dataset.preview)));
}
function openModal(src) { $('modal-image').src = src; $('image-modal').hidden = false; }
function closeModal() { $('image-modal').hidden = true; $('modal-image').removeAttribute('src'); }
async function loadHistory() {
  try {
    const response = await fetch('/api/historial?tipo=todos', { cache: 'no-store' });
    const data = await response.json();
    records = data.registros || [];
    $('all-count').textContent = records.length;
    $('normal-count').textContent = records.filter(record => record.tipo === 'normal').length;
    $('tests-count').textContent = records.filter(record => record.tipo === 'pruebas').length;
    render();
    $('history-updated').textContent = `Actualizado ${new Date().toLocaleTimeString('es-CO')}`;
  } catch (error) { $('history-summary').textContent = 'No se pudo cargar el historial'; console.warn(error); }
}
document.querySelectorAll('.history-tab').forEach(tab => tab.addEventListener('click', () => { activeType = tab.dataset.type; document.querySelectorAll('.history-tab').forEach(item => item.classList.remove('active')); tab.classList.add('active'); render(); }));
$('history-search').addEventListener('input', render);
$('modal-close').addEventListener('click', closeModal);
$('image-modal').addEventListener('click', event => { if (event.target.id === 'image-modal') closeModal(); });
loadHistory();
setInterval(loadHistory, 5000);
