// STEP 5 (GSO 4.13): time-bin timetable, detail panel and Plotly charts.
// Every number comes from the server (centre vs mean of the other N-1 sensors); nothing is recalculated here.
(() => {
  const node = document.getElementById('analysis-data');
  if (!node) return;
  const data = JSON.parse(node.textContent);
  const VARS = ['temperature', 'humidity'];
  const BIN = data.binMinutes;
  const COLORS = {center: '#c83e59', mean: '#56748a', other: '#b9b1b0', rmse: '#c83e59', mae: '#efa3ab', tol: '#b07a37', hold: '#d9d2d1', grid: '#eeeaf0', ink: '#666474', spread: '#8aa3b5', spreadMax: '#56748a'};
  const stamps = data.timeseries.stamps;
  const STATUS = {within: '이내', caution: '주의', exceed: '초과', hold: '보류', unset: '기준 없음', nodata: '관측 없음'};
  const STEP = data.intervalMinutes || 5;
  const pct = value => value === null || value === undefined ? '—' : `${Math.round(Number(value) * 100)}%`;
  const pad = number => String(number).padStart(2, '0');
  const fixed = (value, digits = 3) => value === null || value === undefined ? '—' : Number(value).toFixed(digits);
  const signed = (value, digits = 2) => value === null || value === undefined ? '—' : `${Number(value) > 0 ? '+' : ''}${Number(value).toFixed(digits)}`;
  const escape = text => String(text ?? '').replace(/[&<>"']/g, ch => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[ch]));
  const binOf = stamp => Math.floor((Number(stamp.slice(11, 13)) * 60 + Number(stamp.slice(14, 16))) / BIN);
  const baseLayout = extra => ({
    margin: {l: 52, r: 16, t: 10, b: 40}, paper_bgcolor: 'rgba(0,0,0,0)', plot_bgcolor: 'rgba(0,0,0,0)',
    font: {family: 'Pretendard, sans-serif', color: COLORS.ink, size: 12},
    legend: {orientation: 'h', y: 1.12, x: 0}, hovermode: 'x unified', ...extra,
  });
  const config = {displayModeBar: 'hover', responsive: true, displaylogo: false, modeBarButtonsToRemove: ['select2d', 'lasso2d'], toImageButtonOptions: {format: 'png', scale: 2}};
  const hasPlotly = () => typeof window.Plotly !== 'undefined';
  const others = data.others;

  // ---------- timetable selection ----------
  const rows = [...document.querySelectorAll('.plan-row')];
  const detail = document.getElementById('hour-detail');
  let selected = null;

  function pairTable(item, unit) {
    if (!item.pairs.length) return '';
    const body = item.pairs.map(pair => `<tr><td>${escape(pair.sensor)}</td><td>${fixed(pair.bias, 2)}</td><td>${fixed(pair.rmse, 2)}</td><td>${fixed(pair.max_abs, 1)}</td></tr>`).join('');
    return `<div class="table-wrap pair-table"><table><thead><tr><th>비교 센서</th><th>평균(중앙−센서)</th><th>RMSE</th><th>최대 |차이|</th></tr></thead><tbody>${body}</tbody></table></div><p class="detail-foot">단위 ${unit} · 중앙 ${escape(data.center)}와 각 센서의 개별 차이(같은 동시 관측 시각)</p>`;
  }

  function variableBlock(key, index) {
    const variable = data.variables[key];
    const item = variable.bins[index];
    const unit = variable.unit;
    const daily = item.daily.map(day => `<li class="${day.valid ? '' : 'is-thin'}"><span>${day.date.slice(5)}</span><b>${fixed(day.rmse, 2)}${unit}</b><small class="${day.bias > 0 ? 'bias-up' : day.bias < 0 ? 'bias-down' : ''}">평균편차 ${signed(day.bias)}</small><small>n ${day.n}${day.valid ? '' : ' · 유효일 아님'}</small></li>`).join('') || '<li class="is-thin">관측 없음</li>';
    const spreadAt = item.spread_max_at ? `${item.spread_max_at.slice(5)}${item.spread_max_count > 1 ? ` 외 ${item.spread_max_count - 1}회` : ''}` : '—';
    const spreadWho = item.spread_high ? `최고 ${escape(item.spread_high)} · 최저 ${escape(item.spread_low)}` : (item.spread_max === 0 ? '모든 센서 같은 값' : '—');
    const holdNote = item.status === 'hold' && item.computable ? ' · RMSE는 참고값' : '';
    const rangeTol = variable.rangeTolerance;
    const TIER = {dominant: '우세', note: '참고', none: '없음', na: '계산 불가'};
    const NAMES = data.cancelNames || {sync: '센서 간 상쇄', date: '날짜 간 상쇄'};
    const res = variable.resolution;
    const resNote = small => small ? ` <b class="spatial-flag flag-res">분해능 주의</b> 지워진 크기가 기록 단위(${res ?? '?'}${unit})의 절반보다 작습니다.` : '';
    const tierChip = tier => `<span class="tier-chip tier-${tier}">${TIER[tier] || ''}</span>`;
    const syncLine = item.n
      ? `${tierChip(item.cancel_tier)} 사라진 차이 <b>${pct(item.cancel_share)}</b> · 개별 차이 크기 평균 ${fixed(item.indiv_mean, 3)}${unit} 중 K 평균 ${fixed(item.cancel_mean, 3)}${unit} · 비교 센서가 중앙 양쪽에 있던 칸 ${item.opposite_slots}/${item.n} (${pct(item.opposite_ratio)})${resNote(item.cancel_resolution_caution)}`
      : '관측 없음';
    const dateLine = item.date_cancel_days
      ? `${tierChip(item.date_cancel_tier)} 사라진 편차 <b>${pct(item.date_cancel_share)}</b> · 유효일 ${item.date_cancel_days}일 평균편차 크기 평균 ${fixed(item.date_cancel_size, 3)}${unit} → 남은 구간 평균편차 ${fixed(item.date_cancel_net, 3)}${unit}${item.daily_bias_cancel ? ' · 부호 엇갈림' : ' · 부호 같음'}${resNote(item.date_cancel_resolution_caution)}`
      : '유효일 없음';
    const hidden = item.cancel_hidden_by_exceed ? `<p class="detail-foot">① 일치도가 이미 '초과'라 상쇄 배지는 달지 않았습니다(중복 경고 방지). 값은 위와 같습니다.</p>` : '';
    const primary = item.spatial_flags.filter(flag => flag.level === 'primary');
    const watch = item.spatial_flags.filter(flag => flag.level === 'resolution');
    const spatialBox = (primary.length ? `<p class="detail-alert">${primary.map(flag => `<b class="spatial-flag flag-${escape(flag.key)}">${escape(flag.short)}</b>`).join(' ')} 일치도 판정과 별개로 확인하세요: ${escape(primary.map(flag => flag.reason).join(', '))}</p>` : '')
      + (watch.length ? `<p class="detail-alert is-res">${watch.map(flag => `<b class="spatial-flag flag-${escape(flag.key)} is-res">${escape(flag.short)}?</b>`).join(' ')} 분해능 주의: ${escape(watch.map(flag => flag.reason).join(', '))}</p>` : '');
    const cancelBlock = `
        <h4 class="detail-sub">상쇄 지표 · 배지와 무관하게 항상 표시 <small>(우세 기준 ${pct(data.cancelThreshold)}${data.cancelNote ? ` · 참고 ${pct(data.cancelNote)} 초과` : ''})</small></h4>
        <dl class="detail-metrics cancel-metrics">
          <div class="is-wide"><dt>${escape(NAMES.sync)} · 같은 시각, 센서들의 편차가 평균 과정에서 상쇄</dt><dd class="dd-text">${syncLine}</dd></div>
          <div class="is-wide"><dt>${escape(NAMES.date)} · 같은 시간대, 날짜별 평균편차가 날짜 통합 과정에서 상쇄</dt><dd class="dd-text">${dateLine}</dd></div>
        </dl>${hidden}`;
    return `
      <section class="detail-var">
        <header><h3>${escape(variable.label)}</h3><span class="status-chip status-${item.status}">${STATUS[item.status] || ''}</span></header>
        <p class="detail-status">① ${escape(item.status_label)}${holdNote}${variable.tolerance ? ` · 허용 기준 ${variable.tolerance}${unit}` : ''}</p>
        ${spatialBox}
        <dl class="detail-metrics">
          <div class="is-key"><dt>일치도 RMSE · 중앙 vs 나머지 ${data.othersCount}개 평균</dt><dd>${escape(item.rmse_text)}<small>${unit}</small></dd></div>
          <div><dt>정밀값 (판정에 쓴 값)</dt><dd>${fixed(item.rmse, 6)}<small>${unit}</small></dd></div>
          <div><dt>MAE</dt><dd>${fixed(item.mae)}<small>${unit}</small></dd></div>
          <div><dt>평균편차 (중앙 − 비교 평균)</dt><dd>${fixed(item.bias)}<small>${unit}</small></dd></div>
          <div><dt>한 시점 최대 |중앙 − 비교 평균|</dt><dd>${fixed(item.max_abs)}<small>${unit}</small></dd></div>
          <div><dt>관측 n / 기대 칸 (${escape(data.intervalLabel)})</dt><dd>${item.n} / ${item.expected}</dd></div>
          <div><dt>유효일 / 관측일</dt><dd>${item.valid_days} / ${item.days}일 <small>(하루 ${item.min_slots}/${item.max_slots_per_day}개 이상)</small></dd></div>
          <div><dt>판정 가능</dt><dd>${item.judgeable ? '예' : '아니오'}</dd></div>
        </dl>
        <h4 class="detail-sub">② 공간적 차이 · 센서 간 범위 R (중앙 포함 ${others.length + 1}개) <span class="status-chip status-${item.range_status}">${escape(item.range_short || '')}</span></h4>
        <dl class="detail-metrics">
          <div><dt>범위 구간 평균</dt><dd>${escape(item.spread_text)}<small>${unit}</small></dd></div>
          <div><dt>범위 구간 최대</dt><dd>${fixed(item.spread_max, 2)}<small>${unit}</small></dd></div>
          ${rangeTol ? `<div><dt>범위 기준 초과 칸 비율</dt><dd>${pct(item.spread_over_ratio)}</dd></div>` : ''}
          <div class="is-wide"><dt>최대 범위 시각 · 센서</dt><dd class="dd-text">${escape(spreadAt)} · ${spreadWho}</dd></div>
        </dl>
        <p class="detail-foot">${escape(item.range_label || '')}${rangeTol ? ` · 범위 기준 ${rangeTol}${unit}` : ''}. K는 수학적 상쇄이며 작물 위험을 뜻하지 않습니다.</p>
        ${cancelBlock}
        ${pairTable(item, unit)}
        <h4 class="detail-sub">날짜별 일치도 RMSE · 평균편차 ${item.daily_rmse_min !== null ? `(유효일 범위 ${fixed(item.daily_rmse_min, 2)} ~ ${fixed(item.daily_rmse_max, 2)}${unit})` : ''}</h4>
        <ul class="daily-list">${daily}</ul>
        <div class="detail-chart" id="detail-chart-${key}"></div>
      </section>`;
  }

  // One line per day: x = 5-min slot within the bin, y = single-slot difference (centre - mean of the others).
  function binSeries(key, index) {
    const ts = data.timeseries[key];
    const days = new Map();
    stamps.forEach((stamp, position) => {
      if (binOf(stamp) !== index) return;
      const day = stamp.slice(0, 10);
      if (!days.has(day)) days.set(day, {x: [], y: []});
      days.get(day).x.push(stamp.slice(11, 16));
      days.get(day).y.push(ts.diff[position]);
    });
    return [...days.entries()].filter(([, series]) => series.y.some(value => value !== null));
  }

  function slotLabels(index) {
    const start = index * BIN;
    const labels = [];
    for (let minute = Math.ceil(start / STEP) * STEP; minute < start + BIN; minute += STEP) labels.push(`${pad(Math.floor(minute / 60))}:${pad(minute % 60)}`);
    return labels;
  }

  function drawDetailCharts(index) {
    if (!hasPlotly()) return;
    const palette = ['#c83e59', '#56748a', '#b07a37', '#6f9a7e', '#8e6bb0', '#d97f5c', '#4f8fb8'];
    for (const key of VARS) {
      const target = document.getElementById(`detail-chart-${key}`);
      if (!target) continue;
      const variable = data.variables[key];
      const traces = binSeries(key, index).map(([day, series], order) => ({
        x: series.x, y: series.y, name: day.slice(5).replace('-', '/'), mode: 'lines+markers', connectgaps: false,
        line: {color: palette[order % palette.length], width: 2}, marker: {size: 5},
        hovertemplate: `${day} %{x}<br>중앙−비교 평균 %{y:.2f}${variable.unit}<extra></extra>`,
      }));
      const shapes = [{type: 'line', xref: 'paper', x0: 0, x1: 1, y0: 0, y1: 0, line: {color: '#c9bfbe', width: 1}}];
      if (variable.tolerance) [-1, 1].forEach(sign => shapes.push({type: 'line', xref: 'paper', x0: 0, x1: 1, y0: sign * variable.tolerance, y1: sign * variable.tolerance, line: {color: COLORS.tol, width: 1, dash: 'dash'}}));
      Plotly.react(target, traces, baseLayout({
        height: 200, margin: {l: 44, r: 8, t: 26, b: 30}, shapes, hovermode: 'closest',
        title: {text: `시점별 차이 (중앙 − 나머지 ${data.othersCount}개 평균, ${variable.unit}) · 날짜별 선`, font: {size: 11}, x: 0, y: 0.98},
        yaxis: {gridcolor: COLORS.grid, zeroline: false},
        xaxis: {type: 'category', categoryorder: 'array', categoryarray: slotLabels(index), showgrid: false, tickangle: 0, dtick: Math.max(1, Math.round(slotLabels(index).length / 6))},
        legend: {orientation: 'h', y: -0.25, x: 0, font: {size: 10}},
      }), {...config, displayModeBar: false});
    }
  }

  function select(index, {scroll = false} = {}) {
    selected = index;
    rows.forEach(row => row.setAttribute('aria-pressed', String(Number(row.dataset.bin) === index)));
    const spec = data.variables.temperature.bins[index];
    detail.innerHTML = `<div class="detail-head"><span class="eyebrow">선택 시간대 · ${BIN === 30 ? '30분' : '1시간'}</span><h2>${escape(spec.label)}</h2><p>${spec.start} 이상 ${spec.end} 미만. 날짜가 달라도 이 시각 구간의 ${escape(data.intervalLabel)} 동시 관측을 모두 모아 다시 계산한 값입니다. 한 시점의 차이는 아래 그래프에서 확인합니다.</p></div>${VARS.map(key => variableBlock(key, index)).join('')}`;
    drawDetailCharts(index);
    if (scroll && window.matchMedia('(max-width: 1100px)').matches) detail.scrollIntoView({behavior: 'smooth', block: 'start'});
  }

  rows.forEach(row => row.addEventListener('click', () => select(Number(row.dataset.bin), {scroll: true})));
  document.querySelectorAll('.attention-hour').forEach(button => button.addEventListener('click', () => {
    select(Number(button.dataset.bin));
    document.getElementById('timetable').scrollIntoView({behavior: 'smooth', block: 'start'});
  }));
  const judged = data.variables.temperature.bins.filter(item => !['hold', 'nodata'].includes(item.status) && item.rmse !== null);
  const initial = judged.length ? judged.reduce((a, b) => (b.rmse > a.rmse ? b : a)).index : 0;
  select(initial);

  // ---------- overview charts ----------
  function drawCharts() {
    if (!hasPlotly()) {
      document.querySelectorAll('.chart').forEach(chart => { chart.innerHTML = '<p class="muted">그래프 라이브러리를 불러오지 못했습니다. 결과 CSV를 내려받아 확인할 수 있습니다.</p>'; });
      return;
    }
    const labels = data.variables.temperature.bins.map(item => item.label);
    const dtick = BIN === 60 ? 2 : 4;
    const xaxis = {type: 'category', showgrid: false, tickangle: BIN === 60 ? 0 : -35, dtick, tickfont: {size: 10}};
    for (const key of VARS) {
      const variable = data.variables[key];
      const holds = variable.bins.map(item => item.status === 'hold' || item.status === 'nodata');
      const shapes = variable.tolerance ? [{type: 'line', xref: 'paper', x0: 0, x1: 1, y0: variable.tolerance, y1: variable.tolerance, line: {color: COLORS.tol, width: 1.5, dash: 'dash'}}] : [];
      const binsChart = document.getElementById(`chart-bins-${key}`);
      Plotly.newPlot(binsChart, [
        {type: 'bar', x: labels, y: variable.bins.map(item => item.rmse), name: '일치도 RMSE (핵심)', marker: {color: holds.map(hold => hold ? COLORS.hold : COLORS.rmse)}, customdata: variable.bins.map(item => [item.label, item.n, item.valid_days, STATUS[item.status]]), hovertemplate: `%{customdata[0]} RMSE %{y:.3f}${variable.unit}<br>n %{customdata[1]} · 유효일 %{customdata[2]} · %{customdata[3]}<extra></extra>`},
        {type: 'bar', x: labels, y: variable.bins.map(item => item.mae), name: 'MAE (보조)', marker: {color: holds.map(hold => hold ? '#ece7e6' : COLORS.mae)}, hovertemplate: `%{x} MAE %{y:.3f}${variable.unit}<extra></extra>`},
      ], baseLayout({height: 300, barmode: 'group', bargap: 0.25, shapes, hovermode: 'closest', yaxis: {title: {text: variable.unit}, gridcolor: COLORS.grid, rangemode: 'tozero'}, xaxis}), config);
      binsChart.on('plotly_click', event => select(event.points[0].pointIndex));

      const spreadChart = document.getElementById(`chart-spread-${key}`);
      const rangeShapes = variable.rangeTolerance ? [{type: 'line', xref: 'paper', x0: 0, x1: 1, y0: variable.rangeTolerance, y1: variable.rangeTolerance, line: {color: COLORS.tol, width: 1.5, dash: 'dash'}}] : [];
      Plotly.newPlot(spreadChart, [
        {type: 'bar', x: labels, y: variable.bins.map(item => item.spread_mean), name: '구간 평균 최대−최소', marker: {color: COLORS.spread}, customdata: variable.bins.map(item => [item.label]), hovertemplate: `%{customdata[0]} 평균 %{y:.2f}${variable.unit}<extra></extra>`},
        {type: 'scatter', mode: 'markers', x: labels, y: variable.bins.map(item => item.spread_max), name: '구간 최대', marker: {color: COLORS.spreadMax, size: 7, symbol: 'diamond'}, customdata: variable.bins.map(item => [item.spread_max_at || '—', item.spread_high || '—', item.spread_low || '—']), hovertemplate: `최대 %{y:.2f}${variable.unit} · %{customdata[0]}<br>최고 %{customdata[1]} · 최저 %{customdata[2]}<extra></extra>`},
        {type: 'scatter', mode: 'lines+markers', x: labels, y: variable.bins.map(item => item.cancel_share === null ? null : item.cancel_share * 100), name: '센서 간 상쇄 비율(%)', yaxis: 'y2', line: {color: COLORS.center, width: 1.5, dash: 'dot'}, marker: {size: 5, symbol: 'circle-open'}, connectgaps: false, hovertemplate: '%{x} 센서 간 상쇄 %{y:.0f}%<extra></extra>'},
      ], baseLayout({height: 300, hovermode: 'closest', shapes: rangeShapes, yaxis: {title: {text: variable.unit}, gridcolor: COLORS.grid, rangemode: 'tozero'}, yaxis2: {overlaying: 'y', side: 'right', range: [0, 100], title: {text: '센서 간 상쇄 %'}, showgrid: false}, xaxis}), config);
      spreadChart.on('plotly_click', event => select(event.points[0].pointIndex));

      const ts = data.timeseries[key];
      const traces = others.map(sensor => ({x: stamps, y: ts[sensor], name: `비교 ${sensor}`, mode: 'lines', line: {color: COLORS.other, width: 1}, connectgaps: false, yaxis: 'y'}));
      traces.push({x: stamps, y: ts.mean_others, name: `비교 센서 평균(${data.othersCount}개)`, mode: 'lines', line: {color: COLORS.mean, width: 2}, connectgaps: false, yaxis: 'y'});
      traces.push({x: stamps, y: ts[data.center], name: `중앙 ${data.center}`, mode: 'lines', line: {color: COLORS.center, width: 2}, connectgaps: false, yaxis: 'y'});
      traces.push({x: stamps, y: ts.diff, name: '차이 (중앙 − 비교 평균)', mode: 'lines', line: {color: COLORS.center, width: 1}, fill: 'tozeroy', fillcolor: 'rgba(200,62,89,.12)', connectgaps: false, yaxis: 'y2'});
      const tolShapes = variable.tolerance ? [-1, 1].map(sign => ({type: 'line', xref: 'paper', yref: 'y2', x0: 0, x1: 1, y0: sign * variable.tolerance, y1: sign * variable.tolerance, line: {color: COLORS.tol, width: 1, dash: 'dash'}})) : [];
      Plotly.newPlot(document.getElementById(`chart-series-${key}`), traces, baseLayout({
        height: 460, shapes: tolShapes,
        xaxis: {type: 'date', showgrid: false, tickformat: '%m/%d\n%H:%M', rangeslider: {visible: false}},
        yaxis: {domain: [0.36, 1], title: {text: `${variable.label}`}, gridcolor: COLORS.grid},
        yaxis2: {domain: [0, 0.27], title: {text: `차이 (${variable.unit})`}, gridcolor: COLORS.grid, zeroline: true, zerolinecolor: '#c9bfbe'},
      }), config);
    }
    const temperature = data.variables.temperature;
    Plotly.newPlot(document.getElementById('chart-coverage'), [
      {type: 'bar', x: labels, y: temperature.bins.map(item => item.n), name: `사용한 동시 관측 n (${data.intervalLabel})`, marker: {color: '#e8c9cd'}, hovertemplate: '%{x} n %{y}<extra></extra>'},
      {type: 'scatter', mode: 'lines+markers', x: labels, y: temperature.bins.map(item => item.days), name: '관측일', yaxis: 'y2', line: {color: COLORS.mean, width: 2}},
      {type: 'scatter', mode: 'lines+markers', x: labels, y: temperature.bins.map(item => item.valid_days), name: '유효일', yaxis: 'y2', line: {color: COLORS.center, width: 2, dash: 'dot'}},
    ], baseLayout({height: 260, hovermode: 'x unified', yaxis: {title: {text: 'n'}, gridcolor: COLORS.grid, rangemode: 'tozero'}, yaxis2: {overlaying: 'y', side: 'right', title: {text: '일'}, rangemode: 'tozero', dtick: 1, showgrid: false}, xaxis}), config);
  }

  if (document.readyState === 'complete') drawCharts();
  else window.addEventListener('load', drawCharts);
  window.addEventListener('load', () => { if (selected !== null) drawDetailCharts(selected); });
})();
