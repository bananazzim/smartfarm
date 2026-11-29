// STEP 4: live sensor-position check. Reuses the existing greenhouse model (greenhouse-model.js).
// The coordinate list keeps working when WebGL or the CDN is unavailable.
const data = JSON.parse(document.getElementById('scene-data').textContent);
const form = document.getElementById('sensor-form');
const frame = document.getElementById('scene-frame');
const statusNode = document.getElementById('scene-status');
const labelsNode = document.getElementById('scene-labels');
const {length: L, width: W, height: H, shape} = data;
const rows = [...form.querySelectorAll('.sensor-row')];
const fmt = value => Number(value).toFixed(2).replace(/\.?0+$/, '');
let redraw = () => {};

// Mirror of sensors.geometry.validate_position (server is authoritative).
function positionError(x, y, z) {
  const bounds = {x: L, y: W, z: H};
  for (const [axis, value] of Object.entries({x, y, z})) {
    if (!Number.isFinite(value) || value < 0 || value > bounds[axis]) return `${axis.toUpperCase()}: 0~${fmt(bounds[axis])}m 범위를 벗어났습니다.`;
  }
  if (shape === 'single') {
    const cross = (y - W / 2) / (W / 2);
    const roof = H * (0.68 + 0.32 * Math.sqrt(Math.max(0, 1 - cross * cross)));
    if (z > roof + 1e-6) return `Z: 이 위치의 아치 지붕 높이(${fmt(roof)}m)보다 높습니다.`;
  }
  return '';
}

function readRows() {
  const center = form.querySelector('input[name="center"]:checked')?.value || '';
  return rows.map(row => {
    const index = Number(row.dataset.index);
    const sensor = data.sensors.find(item => item.index === index);
    const values = ['x', 'y', 'z'].map(axis => row.querySelector(`[data-axis="${axis}"]`).value.trim());
    const filled = values.filter(value => value !== '').length;
    const [x, y, z] = values.map(value => value === '' ? null : Number(value.replace(',', '.')));
    let error = '';
    if (filled && filled < 3) error = 'X·Y·Z를 모두 입력하거나 모두 비워 주세요.';
    else if (filled === 3) error = positionError(x, y, z);
    const included = row.querySelector(`[name="include_${index}"]`).checked;
    const csv = sensor.csv;
    const csvDiff = csv.every(value => value !== null) && filled === 3 && [x, y, z].some((value, i) => Math.abs(value - csv[i]) > 1e-6);
    return {row, index, label: sensor.label, x, y, z, placed: filled === 3 && !error, error, included, isCenter: sensor.label === center, csvDiff, rows: sensor.rows};
  });
}

// Mirror of studies.center.recommend_center (server is authoritative and re-checks on submit).
const TIE_TOLERANCE_M = 0.001;
function recommend(state) {
  const candidates = state.filter(item => item.included && item.rows > 0);
  if (!candidates.length) return {status: 'unavailable', reason: '분석에 포함한 센서가 없습니다.', distances: new Map()};
  const missing = candidates.filter(item => !Number.isFinite(item.x) || !Number.isFinite(item.y)).map(item => item.label);
  if (missing.length) return {status: 'unavailable', reason: `좌표가 없는 센서가 있어(${missing.join(', ')}) 자동 추천을 하지 않습니다. 중앙 센서를 직접 선택해 주세요.`, distances: new Map()};
  const distances = candidates.map(item => ({label: item.label, distance: Math.round(Math.hypot(item.x - L / 2, item.y - W / 2) * 1e4) / 1e4})).sort((a, b) => a.distance - b.distance);
  const best = distances[0].distance;
  const tied = distances.filter(item => item.distance - best <= TIE_TOLERANCE_M).map(item => item.label);
  const map = new Map(distances.map(item => [item.label, item.distance]));
  if (tied.length > 1) return {status: 'tie', reason: `${tied.join(', ')}이(가) 온실 중심에서 같은 거리(${best.toFixed(3)} m)입니다. 실제 중앙 센서를 직접 선택해 주세요.`, distances: map};
  return {status: 'ok', sensor: tied[0], distance: best, distances: map};
}

const recCard = document.getElementById('recommend-card');
const initialCenter = form.querySelector('input[name="center"]:checked')?.value || '';
let manualCenter = initialCenter;
let lastMode = '';

function centerMode(rec) {
  if (rec.status !== 'ok') return 'manual';
  const decision = form.querySelector('input[name="center_decision"]:checked')?.value || '';
  return decision === 'accept' ? 'accept' : decision === 'manual' ? 'manual' : 'pending';
}

function setCenterRadio(label) {
  form.querySelectorAll('input[name="center"]').forEach(input => { input.checked = input.value === label; });
}

function updateRecommendation() {
  const rec = recommend(readRows());
  recCard.dataset.status = rec.status;
  recCard.querySelector('[data-rec-ok]').hidden = rec.status !== 'ok';
  const other = recCard.querySelector('[data-rec-other]');
  other.hidden = rec.status === 'ok';
  if (rec.status !== 'ok') other.textContent = rec.reason;
  recCard.querySelectorAll('[data-rec-sensor]').forEach(node => { node.textContent = rec.sensor || ''; });
  recCard.querySelector('[data-rec-input]').value = rec.sensor || '';
  const distanceNode = recCard.querySelector('[data-rec-distance]');
  if (distanceNode) distanceNode.textContent = rec.status === 'ok' ? fmt(rec.distance) : '';
  const conflict = recCard.querySelector('[data-rec-conflict]');
  conflict.hidden = !(rec.status === 'ok' && data.locationCenter && data.locationCenter !== rec.sensor);
  rows.forEach(row => {
    const sensor = data.sensors.find(item => item.index === Number(row.dataset.index));
    const node = row.querySelector('[data-distance]');
    const distance = rec.distances.get(sensor.label);
    node.textContent = distance === undefined ? '' : `· 중심까지 수평 ${fmt(distance)} m${rec.status === 'ok' && rec.sensor === sensor.label ? ' · 추천' : ''}`;
  });
  const mode = centerMode(rec);
  form.dataset.centerMode = mode;
  if (mode === 'accept' || mode === 'pending') setCenterRadio(rec.sensor);
  else if (lastMode === 'accept' || lastMode === 'pending') setCenterRadio(manualCenter);
  lastMode = mode;
  return {rec, mode};
}

form.addEventListener('change', event => {
  if (event.target.name === 'center' && form.dataset.centerMode === 'manual') manualCenter = event.target.value;
});

function updatePanel() {
  const {rec, mode} = updateRecommendation();
  const state = readRows();
  const centerItem = state.find(item => item.isCenter);
  const compare = state.filter(item => item.included && !item.isCenter && item.rows > 0).map(item => item.label);
  const excluded = state.filter(item => !item.included).map(item => item.label);
  const roleLine = document.getElementById('role-line');
  const centerText = centerItem ? `${centerItem.label}${mode === 'pending' ? ' (추천 후보 · 확인 전)' : ''}` : '미선택';
  roleLine.innerHTML = '';
  [[`중앙 1개 · ${centerText}`, 'role-center'], [`비교 ${compare.length}개 · ${compare.join(', ') || '—'}`, 'role-other'], ...(excluded.length ? [[`분석 제외 · ${excluded.join(', ')}`, 'role-off']] : [])].forEach(([text, cls]) => {
    const chip = document.createElement('span');
    chip.className = `role-chip ${cls}`;
    chip.textContent = text;
    roleLine.append(chip);
  });
  if (rec.status === 'ok' && mode === 'pending') {
    const hint = document.createElement('span');
    hint.className = 'muted';
    hint.textContent = '위 질문에 답해야 중앙 센서가 확정됩니다.';
    roleLine.append(hint);
  }
  for (const item of state) {
    item.row.classList.toggle('is-center', item.isCenter);
    item.row.classList.toggle('is-off', !item.included);
    item.row.classList.toggle('has-error', Boolean(item.error));
    const errorNode = item.row.querySelector('[data-row-error]');
    if (item.error) { errorNode.hidden = false; errorNode.textContent = item.error; }
    else if (!errorNode.dataset.server || errorNode.dataset.server === 'cleared') { errorNode.hidden = true; errorNode.textContent = ''; }
    const diff = item.row.querySelector('[data-csv-diff]');
    if (diff) diff.hidden = !item.csvDiff;
  }
  const center = state.find(item => item.isCenter);
  const offset = document.getElementById('note-offset');
  if (center && center.placed) {
    const dx = center.x - L / 2, dy = center.y - W / 2;
    offset.textContent = `${fmt(Math.hypot(dx, dy))} m (X ${dx >= 0 ? '+' : ''}${fmt(dx)} · Y ${dy >= 0 ? '+' : ''}${fmt(dy)}) · 길이 ${Math.round(center.x / L * 100)}% · 폭 ${Math.round(center.y / W * 100)}% 지점`;
  } else {
    offset.textContent = center ? `${center.label}: 좌표 미입력 · 현장 기록으로 확인 필요` : '중앙 센서 미선택';
  }
  const heights = state.filter(item => item.placed && item.included).map(item => item.z);
  document.getElementById('note-height').textContent = heights.length
    ? `${fmt(Math.min(...heights))} ~ ${fmt(Math.max(...heights))} m (차이 ${fmt(Math.max(...heights) - Math.min(...heights))} m)${heights.length > 1 && Math.max(...heights) - Math.min(...heights) > 0.05 ? ' · 센서 높이가 서로 다릅니다' : ''}`
    : '좌표 미입력';
  redraw(state);
}

form.addEventListener('input', updatePanel);
form.addEventListener('change', updatePanel);
rows.forEach(row => {
  const node = row.querySelector('[data-row-error]');
  if (!node.hidden) node.dataset.server = 'shown';
  row.querySelectorAll('input[data-axis]').forEach(input => input.addEventListener('input', () => { node.dataset.server = 'cleared'; }));
});

function fail(error) {
  frame.dataset.sceneState = 'error';
  statusNode.hidden = false;
  statusNode.textContent = '3D를 표시하지 못했습니다. 오른쪽 좌표 목록은 그대로 사용할 수 있습니다.';
  console.error('Sensor scene failed:', error);
}

async function start() {
  let timer;
  const [THREE, {OrbitControls}, model, {createRenderScheduler}] = await Promise.race([
    Promise.all([import('three'), import('three/addons/controls/OrbitControls.js'), import('./greenhouse-model.js?v=demo-view-1'), import('./render-scheduler.js')]),
    new Promise((_, reject) => { timer = setTimeout(() => reject(new Error('3D module timeout')), 15000); }),
  ]).finally(() => clearTimeout(timer));
  const canvas = document.getElementById('scene-canvas');
  const size = Math.max(L, W, H);
  const scene = new THREE.Scene();
  scene.background = new THREE.Color('#fff9f7');
  const camera = new THREE.PerspectiveCamera(40, 1, 0.01, Math.max(1000, size * 20));
  const renderer = new THREE.WebGLRenderer({canvas, antialias: true});
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  const controls = new OrbitControls(camera, canvas);
  controls.minDistance = size * 0.4;
  controls.maxDistance = size * 5;
  scene.add(new THREE.HemisphereLight(0xffffff, 0xcbd9e2, 2));
  const light = new THREE.DirectionalLight(0xffffff, 2);
  light.position.set(-L, H * 3, W * 2);
  scene.add(light);
  model.addGreenhouse(THREE, scene, L, W, H, shape);

  // Geometric centre reference (L/2, W/2): floor ring and a vertical guide.
  const ring = new THREE.Mesh(new THREE.RingGeometry(size * 0.012, size * 0.02, 32), new THREE.MeshBasicMaterial({color: 0x56748a, side: THREE.DoubleSide}));
  ring.rotation.x = -Math.PI / 2;
  ring.position.set(L / 2, 0.01, 0);
  scene.add(ring);
  const guide = new THREE.Line(new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(L / 2, 0, 0), new THREE.Vector3(L / 2, H, 0)]), new THREE.LineDashedMaterial({color: 0x56748a, dashSize: size * 0.01, gapSize: size * 0.008}));
  guide.computeLineDistances();
  scene.add(guide);

  const group = new THREE.Group();
  scene.add(group);
  const sphere = new THREE.SphereGeometry(size * 0.011, 20, 14);
  const colors = {center: 0xc83e59, other: 0x969a9f, off: 0xd9d4d3};
  let markers = [];
  const labelNodes = new Map();

  function clearMarkers() {
    for (const object of [...group.children]) {
      group.remove(object);
      if (object.geometry && object.geometry !== sphere) object.geometry.dispose();
      object.material?.dispose();
    }
    markers = [];
  }

  redraw = state => {
    clearMarkers();
    for (const item of state) {
      let label = labelNodes.get(item.index);
      if (!label) {
        label = document.createElement('span');
        labelsNode.append(label);
        labelNodes.set(item.index, label);
      }
      label.hidden = !item.placed;
      if (!item.placed) continue;
      const kind = !item.included ? 'off' : item.isCenter ? 'center' : 'other';
      const marker = new THREE.Mesh(sphere, new THREE.MeshStandardMaterial({color: colors[kind], roughness: 0.45}));
      marker.position.copy(model.toScene(THREE, item, W));
      marker.scale.setScalar(item.isCenter ? 1.35 : 1);
      group.add(marker);
      const stem = new THREE.Line(new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(item.x, 0, item.y - W / 2), marker.position.clone()]), new THREE.LineBasicMaterial({color: colors[kind], transparent: true, opacity: 0.7}));
      group.add(stem);
      label.className = `scene-label is-${kind}`;
      label.textContent = `${item.label} · Z ${fmt(item.z)}m`;
      markers.push({marker, label, item});
    }
    scheduler.invalidate();
  };

  function placeLabels() {
    const width = frame.clientWidth, height = frame.clientHeight;
    for (const {marker, label} of markers) {
      const point = marker.position.clone().project(camera);
      label.style.transform = `translate(${(point.x + 1) / 2 * width}px, ${(1 - point.y) / 2 * height}px)`;
      label.hidden = point.z > 1;
    }
  }

  const scheduler = createRenderScheduler({draw() {
    try { renderer.render(scene, camera); placeLabels(); } catch (error) { fail(error); }
  }});
  controls.addEventListener('change', () => scheduler.invalidate());

  const raycaster = new THREE.Raycaster();
  const pointer = new THREE.Vector2();
  canvas.addEventListener('click', event => {
    const bounds = canvas.getBoundingClientRect();
    pointer.set((event.clientX - bounds.left) / bounds.width * 2 - 1, -(event.clientY - bounds.top) / bounds.height * 2 + 1);
    raycaster.setFromCamera(pointer, camera);
    const hit = raycaster.intersectObjects(markers.map(item => item.marker))[0];
    if (!hit) return;
    const found = markers.find(item => item.marker === hit.object);
    found.item.row.scrollIntoView({block: 'nearest', behavior: 'smooth'});
    found.item.row.querySelector('input[data-axis]').focus({preventScroll: true});
  });

  let last = '';
  function resize() {
    const width = Math.max(1, Math.floor(frame.clientWidth)), height = Math.max(1, Math.floor(frame.clientHeight));
    if (`${width}x${height}` === last) return;
    last = `${width}x${height}`;
    renderer.setSize(width, height, false);
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
    model.fitHouseView(THREE, camera, L, W, H);
    scheduler.invalidate();
  }
  const reset = () => { model.resetHouseView(THREE, camera, controls, L, W, H); scheduler.invalidate(); };
  document.getElementById('scene-reset').addEventListener('click', reset);
  new ResizeObserver(resize).observe(frame);
  canvas.addEventListener('webglcontextlost', event => { event.preventDefault(); fail(new Error('WebGL context lost')); });
  resize();
  reset();
  updatePanel();
  frame.dataset.sceneState = 'ready';
  statusNode.hidden = true;
}

updatePanel();
start().catch(fail);
