// STEP 3: optional prefill from a registered greenhouse with the same CSV ID, and a live coordinate check.
(() => {
  const form = document.getElementById('greenhouse-form');
  if (!form) return;
  const field = name => form.querySelector(`[name="${name}"]`);
  document.querySelectorAll('[data-fill-length]').forEach(button => button.addEventListener('click', () => {
    field('length_m').value = button.dataset.fillLength;
    field('width_m').value = button.dataset.fillWidth;
    field('height_m').value = button.dataset.fillHeight;
    const shape = form.querySelector(`[name="shape"][value="${button.dataset.fillShape}"]`);
    if (shape) shape.checked = true;
    check();
  }));
  const hint = document.getElementById('coordinate-hint');
  const warning = document.getElementById('coordinate-warning');
  function check() {
    if (!hint || !warning) return;
    const pairs = [['x', 'length_m', '길이'], ['y', 'width_m', '폭'], ['z', 'height_m', '높이']];
    const problems = pairs.filter(([axis, name]) => {
      const max = Number(hint.dataset['max' + axis.toUpperCase()]);
      const value = Number(field(name).value);
      return field(name).value !== '' && Number.isFinite(max) && value < max;
    }).map(([, , label]) => label);
    warning.hidden = !problems.length;
    warning.textContent = problems.length ? ` 입력한 ${problems.join('·')}가 CSV 좌표 최댓값보다 작습니다.` : '';
  }
  ['length_m', 'width_m', 'height_m'].forEach(name => field(name).addEventListener('input', check));
  check();
})();
