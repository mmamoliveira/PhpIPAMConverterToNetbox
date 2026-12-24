function renderOperationProgress(status) {
  const message = document.getElementById('operation-message');
  const bar = document.getElementById('operation-progress');
  const count = document.getElementById('progress-count');
  const percent = document.getElementById('progress-percent');
  const text = status.message || 'Preparando a operação…';
  if (message.textContent !== text) message.textContent = text;
  const data = status.progress;
  // Older running sessions provide category counts in the status message.
  const category = text.match(/^(?:Processando|Comparando) (.+?) — registro (\d+) de (\d+)\./);
  const total = data?.total ?? Number(category?.[3]);
  const completed = data?.completed ?? Number(category?.[2]);
  if (!Number.isFinite(total) || !Number.isFinite(completed) || total <= 0 || completed < 0 || completed > total) {
    bar.removeAttribute('value');
    bar.removeAttribute('aria-valuetext');
    count.textContent = 'Aguardando contagem de registros';
    percent.textContent = '';
    return;
  }
  const format = new Intl.NumberFormat('pt-BR');
  const value = completed / total * 100;
  const label = data ? 'Total processado' : category[1];
  count.textContent = label + ' · ' + format.format(completed) + ' de ' + format.format(total);
  percent.textContent = Math.floor(value) + '%';
  bar.value = value;
  bar.setAttribute('aria-valuetext', count.textContent + ' · ' + percent.textContent);
}
