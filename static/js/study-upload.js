// STEP 1: drag & drop or pick a CSV, then submit immediately. The server validates everything.
(() => {
  const form = document.getElementById('dropzone');
  if (!form) return;
  const input = document.getElementById('csv-file');
  const title = document.getElementById('dropzone-title');
  const sub = document.getElementById('dropzone-sub');
  const MAX = 5 * 1024 * 1024;

  function fail(message) {
    form.dataset.state = 'error';
    title.textContent = message;
    sub.textContent = '다른 파일을 끌어다 놓거나 눌러서 선택하세요.';
    input.value = '';
  }

  function submit(file) {
    if (!file) return;
    const lower = file.name.toLowerCase();
    if (lower.endsWith('.xlsx') || lower.endsWith('.xls')) return fail('엑셀 파일입니다. Excel에서 "CSV UTF-8"로 저장한 뒤 올려 주세요.');
    if (file.size > MAX) return fail('5MB를 넘는 파일입니다. 기간을 나눠 올려 주세요.');
    form.dataset.state = 'uploading';
    title.textContent = `${file.name} 업로드·검증 중…`;
    sub.textContent = '열을 인식하고 센서·기간을 확인하고 있습니다.';
    form.submit();
  }

  input.addEventListener('change', () => submit(input.files[0]));
  ['dragenter', 'dragover'].forEach(type => form.addEventListener(type, event => {
    event.preventDefault();
    if (form.dataset.state !== 'uploading') form.dataset.state = 'over';
  }));
  ['dragleave', 'dragend'].forEach(type => form.addEventListener(type, event => {
    if (event.target === form || !form.contains(event.relatedTarget)) form.dataset.state = 'idle';
  }));
  form.addEventListener('drop', event => {
    event.preventDefault();
    const files = event.dataTransfer && event.dataTransfer.files;
    if (!files || !files.length) return;
    if (files.length > 1) return fail('파일은 한 번에 하나만 올릴 수 있습니다.');
    try {
      const transfer = new DataTransfer();
      transfer.items.add(files[0]);
      input.files = transfer.files;
    } catch (error) {
      return fail('이 브라우저는 끌어다 놓기를 지원하지 않습니다. 눌러서 파일을 선택해 주세요.');
    }
    submit(files[0]);
  });
})();
