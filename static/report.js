const reportData = JSON.parse(document.getElementById('report-data').textContent);
const plan = JSON.parse(document.getElementById('report-plan').textContent);
const legacyReport = !document.getElementById('report-script')?.dataset.deleteUrl;
const netboxUrl = JSON.parse(document.getElementById('report-netbox-url').textContent);
const typeFilter = document.getElementById('report-kind');
const customerFilter = document.getElementById('report-customer');
const statusFilter = document.getElementById('report-status');
const issueFilter = document.getElementById('report-issue');
const searchFilter = document.getElementById('report-search');
const pageSize = document.getElementById('report-page-size');
const body = document.getElementById('report-body');
const dialog = document.getElementById('object-dialog');
const executeButton = document.getElementById('execute-plan');
const previewButton = document.querySelector('#migration [value=preview]');
const restoreButton = document.querySelector('#restore-lab button');
const restoreAvailable = !restoreButton.disabled;
const numberFormat = new Intl.NumberFormat('pt-BR');
const statusLabels = {
  Planejado: 'A criar', Existente: 'Já existente', Reutilizado: 'Reutilizado',
  Vincular: 'Vincular Tenant', Vinculado: 'Tenant vinculado', Criado: 'Criado',
  Atualizar: 'A atualizar', Atualizado: 'Atualizado', Associado: 'Associado',
  Erro: 'Revisar', Bloqueado: 'Bloqueado', Descartado: 'Descartado',
  Ignorado: 'Ignorado', 'Somente NetBox': 'Somente NetBox'
};
const statusClasses = {
  Planejado: 'planejado', Existente: 'existente', Reutilizado: 'reutilizado',
  Vincular: 'vincular', Vinculado: 'vinculado', Criado: 'criado', Erro: 'erro',
  Atualizar: 'atualizar', Atualizado: 'atualizado', Associado: 'associado',
  Bloqueado: 'bloqueado', Descartado: 'descartado', Ignorado: 'ignorado', 'Somente NetBox': 'only-netbox'
};
const rowsById = new Map(reportData.rows.map(row => [row.row_id, row]));
let excluded = new Set(plan.excluded);
let savedExcluded = new Set(plan.excluded);
let resolutions = new Map(Object.entries(plan.resolutions || {}));
let savedResolutions = new Map(resolutions);
let impactContext = null;
let maskContext = null;
let page = 1;
let filtered = [];
let searchable = [];
let saving = false;
let saveTimer;
let selectionError = '';
let stalePlan = false;
let importingDecisions = false;
let pendingAutomaticRules = null;
let detailRowId = null;
let detailHistory = [];

function normalize(value) {
  return String(value ?? '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
}

function fieldText(fields) {
  return Object.entries(fields || {}).map(([name, value]) => name + ': ' + value).join('\n');
}

function rebuildSearch() {
  searchable = [...rowsById.values()].map(row => ({
    row,
    search: normalize([
      row.kind, row.source_type, row.source_label, row.source_context, row.customer_id,
      row.target_label, row.target_context, row.target_id, row.detail, row.status,
      row.issue?.title, row.issue?.message, row.issue?.dependency_reason,
      fieldText(row.source_fields), fieldText(row.target_fields), fieldText(row.actual_fields)
    ].join(' '))
  }));
}

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function button(className, label, action) {
  const node = element('button', className, label);
  node.type = 'button';
  node.addEventListener('click', event => { event.stopPropagation(); action(event); });
  return node;
}

function checkbox(ids, label) {
  const input = element('input', 'plan-checkbox');
  input.type = 'checkbox';
  input.setAttribute('aria-label', label);
  const count = ids.filter(id => !excluded.has(id)).length;
  input.checked = ids.length > 0 && count === ids.length;
  input.indeterminate = count > 0 && count < ids.length;
  input.disabled = !plan.preview || !ids.length;
  input.addEventListener('click', event => event.stopPropagation());
  input.addEventListener('change', () => changeSelection(ids, input.checked));
  return input;
}

function eligibleRows(list) {
  return list.filter(row => row.selectable).map(row => row.row_id);
}

function stateBadge(status) {
  return element('span', 'badge ' + (statusClasses[status] || ''), statusLabels[status] || status);
}

function chooseCategory(kind, status = 'all') {
  impactContext = null;
  maskContext = null;
  typeFilter.value = kind;
  customerFilter.value = 'all';
  statusFilter.value = status;
  issueFilter.value = 'all';
  searchFilter.value = '';
  filterReport();
  document.getElementById('report-details').scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function renderSummary() {
  const summaryBody = document.getElementById('summary-body');
  const footer = document.getElementById('summary-total');
  summaryBody.replaceChildren();
  footer.replaceChildren();
  const allRows = [...rowsById.values()];
  reportData.summary.forEach(item => {
    const tr = element('tr', 'category-row' + (typeFilter.value === item.kind ? ' active-category' : ''));
    const ids = eligibleRows(allRows.filter(row => row.kind === item.kind));
    if (plan.preview) {
      const td = element('td', 'selection-column');
      td.append(checkbox(ids, 'Incluir categoria ' + item.kind));
      tr.append(td);
    }
    const name = element('td', 'category-name');
    const category = button('type-link', '', () => chooseCategory(item.kind));
    category.append(element('span', '', item.source_type), element('span', 'conversion-arrow', '→'), element('strong', '', item.kind));
    name.append(category);
    tr.append(name);
    const origin = element('td', 'summary-origin');
    origin.append(element('strong', '', numberFormat.format(item.source)));
    if (plan.preview) origin.append(element('small', 'category-secondary', numberFormat.format(ids.filter(id => !excluded.has(id)).length) + ' selecionados'));
    tr.append(origin);
    const current = element('td');
    current.append(element('strong', '', numberFormat.format(item.current)));
    if (item.unmatched) current.append(button('inventory-sub', numberFormat.format(item.unmatched) + ' sem correspondência', () => chooseCategory(item.kind, 'Somente NetBox')));
    tr.append(current);
    const counts = [
      ['matched', 'compatible', 'matched-count'],
      ['create', plan.preview ? 'Planejado' : 'Criado', 'create-count'],
      ['links', plan.preview ? 'Vincular' : 'Vinculado', 'link-count'],
      ['updates', plan.preview ? 'Atualizar' : 'Atualizado', 'update-count'],
      ['errors', 'Erro', 'error-count'],
      ['blocked', 'Bloqueado', 'blocked-count'],
      ['discarded', 'Descartado', 'discarded-count']
    ];
    counts.forEach(([field, status, className]) => {
      const td = element('td');
      td.append(button('count-link ' + className, numberFormat.format(item[field]), () => chooseCategory(item.kind, status)));
      tr.append(td);
    });
    tr.append(element('td', 'projected-count', numberFormat.format(item.projected)));
    tr.addEventListener('click', event => {
      if (!event.target.closest('button, input, a')) chooseCategory(item.kind);
    });
    summaryBody.append(tr);
  });
  const total = element('tr');
  if (plan.preview) {
    const selection = element('td', 'selection-column');
    selection.append(checkbox(eligibleRows(allRows), 'Incluir todas as categorias'));
    total.append(selection);
  }
  total.append(element('th', '', 'Total'));
  ['source', 'current', 'matched', 'create', 'links', 'updates', 'errors', 'blocked', 'discarded', 'projected'].forEach(key => {
    total.append(element('td', '', numberFormat.format(reportData.totals[key])));
  });
  footer.append(total);
  document.querySelectorAll('[data-total]').forEach(node => {
    node.textContent = numberFormat.format(reportData.totals[node.dataset.total] || 0);
  });
}

function renderIssues() {
  const groups = document.getElementById('issue-groups');
  const previous = issueFilter.value;
  groups.replaceChildren();
  issueFilter.replaceChildren(new Option('Todas as causas', 'all'));
  reportData.issues.forEach(issue => {
    issueFilter.add(new Option(issue.title, issue.code));
    const chip = button('issue-chip', '', () => {
      impactContext = null;
      maskContext = null;
      typeFilter.value = 'all';
      customerFilter.value = 'all';
      statusFilter.value = 'all';
      searchFilter.value = '';
      issueFilter.value = issue.code;
      filterReport();
      document.getElementById('report-details').scrollIntoView({ behavior: 'smooth', block: 'start' });
    });
    chip.append(element('span', '', issue.title), element('strong', '', numberFormat.format(issue.count)));
    groups.append(chip);
  });
  if (reportData.issues.some(issue => issue.code === previous)) issueFilter.value = previous;
  document.getElementById('issue-section').hidden = reportData.issues.length === 0;
}

function showImpact(rowId, mode, kind = 'all') {
  impactContext = { rowId, mode };
  maskContext = null;
  typeFilter.value = kind;
  customerFilter.value = 'all';
  statusFilter.value = 'all';
  issueFilter.value = 'all';
  searchFilter.value = '';
  if (dialog.open) dialog.close();
  filterReport();
  document.getElementById('report-details').scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function showMaskGroup(group) {
  maskContext = group.id;
  impactContext = null;
  typeFilter.value = 'Endereço IP';
  customerFilter.value = 'all';
  statusFilter.value = 'all';
  issueFilter.value = 'all';
  searchFilter.value = '';
  filterReport();
  document.getElementById('report-details').scrollIntoView({behavior:'smooth',block:'start'});
}

function chooseMask(group, option) {
  if (!plan.preview || stalePlan) return;
  if (!confirm('Manter a versão de ' + numberFormat.format(group.addresses.length) + ' IPs duplicados em ' + option.prefix + '? As outras cópias desses IPs serão descartadas e as resoluções anteriores desses registros serão limpas do plano.')) return;
  group.addresses.forEach(address => address.variants.forEach(variant => {
    if (variant.subnet_id === option.subnet_id) excluded.delete(variant.row_id);
    else excluded.add(variant.row_id);
    resolutions.delete(variant.row_id);
  }));
  selectionError = '';
  showMaskGroup(group);
  updateSelectionBar();
  clearTimeout(saveTimer);
  saveTimer = setTimeout(saveSelection, 150);
}

function renderMaskConflicts() {
  const section = document.getElementById('mask-section');
  const container = document.getElementById('mask-groups');
  const groups = reportData.mask_conflicts || [];
  section.hidden = !groups.length;
  container.replaceChildren();
  groups.forEach(group => {
    const article = element('article', 'mask-group');
    const heading = element('div', 'mask-heading');
    const title = element('div');
    title.append(element('strong', '', numberFormat.format(group.addresses.length) + ' IPs duplicados'), element('span', 'object-context', 'VRF: ' + group.vrf));
    heading.append(title, button('detail-button', 'Ver IPs do grupo →', () => showMaskGroup(group)));
    article.append(heading);
    const choices = element('div', 'mask-options');
    group.options.forEach(option => {
      const variants = group.addresses.flatMap(address => address.variants).filter(variant => variant.subnet_id === option.subnet_id);
      const included = variants.filter(variant => !excluded.has(variant.row_id)).length;
      const card = element('div', 'mask-option');
      const label = element('div');
      label.append(element('strong', 'mask-prefix', option.prefix), element('span', 'object-context', numberFormat.format(included) + ' de ' + numberFormat.format(variants.length) + ' cópias incluídas'));
      card.append(label);
      if (plan.preview) card.append(button('secondary', 'Manter /' + option.mask + ' nesses IPs', () => chooseMask(group, option)));
      choices.append(card);
    });
    article.append(choices);
    container.append(article);
  });
}

let reviewId = null;
let vlanBatchRule = {separator:'|', position:'last', prefix:'', suffix:'', lowercase:false, useSuggestions:null};

function pendingRDGroup() {
  return reportData.review.queue.flatMap(item => {
    const row = rowsById.get(item.row_id);
    if (!row || row.kind !== 'VRF' || excluded.has(row.row_id) || row.field_correction?.field !== 'rd' || row.candidates.length) return [];
    const description = row.target_fields['Descrição'];
    const original = 'RD original phpIPAM: ' + row.field_correction.value;
    const plannedDescription = [description === '—' ? '' : description, original].filter(Boolean).join('\n');
    if ([...plannedDescription].length > 200) return [];
    return [{row, plannedDescription}];
  });
}

function resolveRDGroup() {
  if (!plan.preview || stalePlan || saving) return;
  const group = pendingRDGroup();
  if (!group.length) return;
  if (!confirm('Deixar o RD vazio nas ' + group.length + ' VRFs listadas e preservar cada valor original na descrição? Os objetos dependentes serão recalculados.')) return;
  group.forEach(({row}) => {
    const decision = resolutions.get(row.row_id);
    resolutions.set(row.row_id, {...(decision || {action:'correct'}), corrections:{...(decision?.corrections || {}), rd:''}});
  });
  selectionError = '';
  updateSelectionBar();
  clearTimeout(saveTimer);
  saveTimer = setTimeout(saveSelection, 150);
}

function correspondenceGroups(rows) {
  const groups = new Map();
  const targets = new Map();
  for (const row of rows) {
    if (!row?.selectable || excluded.has(row.row_id) || resolutions.has(row.row_id) ||
        row.candidates.length !== 1 || row.field_correction || !row.candidates[0].can_update) continue;
    const candidate = row.candidates[0];
    const target = row.kind + ':' + candidate.key;
    targets.set(target, (targets.get(target) || 0) + 1);
    const field = row.conflict_field || (row.status === 'Vincular' ? 'tenant' : '');
    if (!candidate.differences.length || (field && !candidate.differences.some(change => change.field === field))) continue;
    const id = 'matches:' + row.kind + ':' + field;
    if (!groups.has(id)) groups.set(id, []);
    groups.get(id).push({row, candidate, target, field});
  }
  for (const [id, items] of groups) {
    groups.set(id, items.filter(item => targets.get(item.target) === 1));
    if (!groups.get(id).length) groups.delete(id);
  }
  return groups;
}

function renderCorrespondences(container, items) {
  const selected = new Set(items.map(item => item.row.row_id));
  const fields = new Set(items[0].field ? [items[0].field] : []);
  const options = element('div', 'batch-fields');
  const labels = new Map();
  items.forEach(({candidate}) => candidate.differences.forEach(change => labels.set(change.field, change.label)));
  for (const [field, name] of labels) {
    const label = element('label', 'check');
    const input = element('input');
    input.type = 'checkbox';
    input.checked = fields.has(field);
    input.onchange = () => {
      if (input.checked) fields.add(field);
      else fields.delete(field);
      refresh();
    };
    label.append(input, element('span', '', name));
    options.append(label);
  }
  const list = element('div', 'vlan-batch-preview batch-matches');
  const previews = [];
  const actions = element('div', 'review-actions');
  const associate = button('secondary', '', () => apply('reuse'));
  const update = button('primary', '', () => apply('update'));
  actions.append(associate, update);
  function apply(action) {
    if (saving || stalePlan || !sameSelection()) return;
    const choices = items.filter(({row}) => selected.has(row.row_id)).map(({row, candidate}) => {
      const chosen = action === 'update' ? candidate.differences.filter(change => fields.has(change.field)).map(change => change.field) : [];
      return [row.row_id, {action, candidate:candidate.key, fields:chosen}];
    }).filter(([, decision]) => action === 'reuse' || decision.fields.length);
    if (!choices.length || !confirm((action === 'reuse' ? 'Associar mantendo os dados do NetBox em ' : 'Preparar a atualização dos campos marcados em ') + choices.length + ' objetos?')) return;
    choices.forEach(([id, decision]) => resolutions.set(id, decision));
    const modal = container.closest('dialog');
    if (modal) modal.close();
    saveSelection();
  }
  function refresh() {
    let updates = 0;
    previews.forEach(({row, candidate, details}) => {
      const changes = candidate.differences.filter(change => fields.has(change.field));
      if (selected.has(row.row_id) && changes.length) updates++;
      details.replaceChildren(...changes.map(change => element('span', '', change.label + ' ? ' + change.before + ' ? ' + change.after)));
    });
    associate.textContent = 'Associar e manter dados do NetBox (' + selected.size + ')';
    update.textContent = 'Atualizar campos no NetBox (' + updates + ')';
    associate.disabled = !selected.size;
    update.disabled = !updates;
  }
  items.forEach(({row, candidate}) => {
    const card = element('article', 'vlan-batch-item');
    const input = element('input');
    input.type = 'checkbox';
    input.checked = true;
    input.setAttribute('aria-label', 'Selecionar ' + row.source_label);
    input.onchange = () => {
      if (input.checked) selected.add(row.row_id);
      else selected.delete(row.row_id);
      refresh();
    };
    const names = element('div', 'vlan-batch-names');
    const details = element('div', 'vlan-batch-names');
    previews.push({row, candidate, details});
    names.append(element('strong', '', row.source_label), element('span', 'object-context', 'NetBox #' + candidate.target_id + ' ? ' + candidate.label + ' ? phpIPAM #' + row.source_fields.ID), details);
    card.append(input, names, button('detail-button', 'Revisar individualmente →', () => {
      const modal = container.closest('dialog');
      if (modal) modal.close();
      openDetails(row.row_id);
    }));
    list.append(card);
  });
  container.append(element('p', 'muted', 'Marque os campos para atualizar. A prévia mostra o valor atual e o do phpIPAM. A associação mantém os campos atuais.'), options, list, actions);
  refresh();
}

function reviewCorrespondences() {
  return correspondenceGroups(reportData.review.queue.map(item => rowsById.get(item.row_id)));
}

function duplicateIPs() {
  return reportData.review.queue.map(item => rowsById.get(item.row_id)).filter(row =>
    row?.kind === 'Endereço IP' && row.status === 'Erro' && !excluded.has(row.row_id) &&
    ['ambiguous', 'ip_duplicate_write'].includes(row.issue?.code) &&
    row.candidates.filter(candidate => candidate.can_update).length > 1);
}

function describeIP(record) {
  const equipment = record.device_name || (record.device_id ? 'Equipamento #' + record.device_id : 'Sem equipamento');
  const port = record.interface_name ? ' · Interface ' + record.interface_name : '';
  return record.address + ' · ' + equipment + port + ' · ' + record.binding + ' · NetBox #' + record.id;
}

function confirmIPAction(groups, action, ids) {
  const linked = action === 'delete_linked';
  const unlink = action === 'unlink';
  const dialog = element('dialog', 'object-dialog ip-confirm');
  const title = unlink ? 'Desvincular interface' : 'Excluir registro do NetBox';
  dialog.setAttribute('aria-label', title);
  dialog.append(element('h2', '', title));
  const chosen = groups.flatMap(group => group.records.filter(record => ids.includes(record.id)));
  const oob = chosen.some(record => record.binding === 'Gerenciamento OOB');
  for (const group of groups) {
    if (!group.records.some(record => ids.includes(record.id))) continue;
    const card = element('section', 'ip-group');
    card.append(element('h3', '', group.address + ' · VRF ' + group.vrf));
    group.records.forEach(record => {
      const affected = ids.includes(record.id);
      const line = element('div', 'ip-confirm-line');
      line.append(element('strong', affected ? 'difference-old' : 'difference-new',
        affected ? (unlink ? 'Desvincular' : 'Excluir') : 'Manter'), element('span', '', describeIP(record)));
      card.append(line);
    });
    dialog.append(card);
  }
  const impact = oob ? 'O equipamento indicado perderá o endereço de gerenciamento OOB no NetBox e o vínculo com a interface.' :
    linked ? 'A exclusão também remove o vínculo com a interface indicada.' :
    unlink ? 'O IP ficará cadastrado sem a atribuição à interface.' : 'A exclusão é permanente no NetBox.';
  dialog.append(element('p', 'notice error', impact));
  const consent = element('label', 'check');
  const checkbox = element('input');
  checkbox.type = 'checkbox';
  consent.append(checkbox, element('span', '', oob ? 'Entendi que o equipamento perderá seu IP de gerenciamento OOB.' : 'Conferi os registros e confirmo esta alteração.'));
  const actions = element('div', 'review-actions');
  const submit = button('restore-button', unlink ? 'Confirmar desvinculação' : 'Confirmar exclusão no NetBox', () => dialog.close('confirm'));
  submit.disabled = true;
  checkbox.onchange = () => { submit.disabled = !checkbox.checked; };
  actions.append(button('secondary', 'Cancelar', () => dialog.close()), submit);
  dialog.append(consent, actions);
  document.body.append(dialog);
  return new Promise(resolve => {
    dialog.addEventListener('close', () => {
      resolve(dialog.returnValue === 'confirm' && checkbox.checked);
      dialog.remove();
    }, {once:true});
    dialog.showModal();
  });
}

async function openDuplicateInventory(focusId = null) {
  if (saving || stalePlan || !sameSelection() || !plan.can_execute || document.getElementById('migration').dataset.connectionDirty === 'true') return;
  const url = document.getElementById('report-script').dataset.deleteUrl;
  const modal = element('dialog', 'object-dialog');
  const header = element('div', 'dialog-heading');
  const close = button('secondary', 'Fechar', () => modal.close());
  header.append(element('h2', '', 'IPs duplicados no NetBox'), close);
  const message = element('p', 'notice', 'Consultando vínculos no NetBox…');
  message.setAttribute('role', 'status');
  const content = element('div');
  modal.append(header, message, content);
  document.body.append(modal);
  modal.addEventListener('close', () => modal.remove());
  modal.showModal();
  const send = async payload => {
    const response = await fetch(url, {method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({csrf:plan.csrf, plan_id:plan.plan_id, revision:plan.revision, ...payload})});
    const result = await response.json();
    if (result.reload) {
      stalePlan = true;
      window.location.reload();
      return null;
    }
    if (!response.ok) throw Error(result.error || 'Falha na consulta ao NetBox.');
    return result;
  };
  const error = err => {
    message.className = 'notice error';
    message.textContent = err.message;
    message.hidden = false;
    message.scrollIntoView({block:'nearest'});
  };
  try {
    const result = await send({action:'inspect'});
    message.hidden = true;
    const apply = async (action, ids) => {
      const prefix = {delete:'EXCLUIR ', delete_linked:'EXCLUIR VINCULADO ', unlink:'DESVINCULAR '}[action];
      const phrase = prefix + ids.sort((a,b) => a-b).join(',');
      const records = result.groups.flatMap(group => group.records).filter(record => ids.includes(record.id));
      const bindings = Object.fromEntries(records.map(record => [record.id, {
        binding:record.binding, device_id:record.device_id, interface_id:record.interface_id
      }]));
      if (!await confirmIPAction(result.groups, action, ids)) return;
      close.disabled = true;
      content.inert = true;
      message.hidden = false;
      message.className = 'notice';
      message.textContent = 'Conferindo os registros e aplicando a alteração…';
      try { await send({action, ids, confirm:phrase, bindings}); }
      catch (err) { error(err); }
      finally { close.disabled = false; content.inert = false; }
    };
    const groups = focusId === null ? result.groups : result.groups.filter(group => group.records.some(record => record.id === focusId));
    renderIPInventory(content, groups, apply);
    if (focusId !== null) {
      const record = groups.flatMap(group => group.records).find(item => item.id === focusId);
      if (record?.can_delete || record?.can_delete_linked) await apply(record.can_delete ? 'delete' : 'delete_linked', [record.id]);
      else error(new Error('Este registro está protegido ou mudou desde a simulação. Confira os vínculos no inventário.'));
    }
  } catch (err) { error(err); }
}

function renderIPInventory(container, groups, apply) {
  const selected = new Set();
  const filters = element('div', 'review-actions');
  const list = element('div', 'batch-matches ip-inventory');
  const remove = button('restore-button', '', () => apply('delete', [...selected]));
  const removeLinked = button('restore-button', '', () => apply('delete_linked', [...selected]));
  const records = groups.flatMap(group => group.records);
  const summary = element('p', 'muted');
  const checks = new Map();
  const refresh = () => {
    const wouldEmpty = groups.some(group => group.records.every(record => selected.has(record.id)));
    const linked = records.filter(record => selected.has(record.id) && record.can_delete_linked).length;
    const mixed = linked > 0 && linked !== selected.size;
    remove.disabled = !selected.size || wouldEmpty || linked > 0;
    removeLinked.disabled = !linked || wouldEmpty || mixed;
    remove.textContent = 'Excluir sem vínculo no NetBox (' + selected.size + ')';
    removeLinked.textContent = 'Excluir IPs vinculados (' + linked + ')';
    summary.textContent = wouldEmpty ? 'Mantenha ao menos um registro de cada IP na mesma VRF.' :
      mixed ? 'Faça a exclusão dos IPs livres e vinculados em etapas separadas.' :
      linked ? 'A exclusão remove os vínculos de interface e de gerenciamento OOB indicados abaixo.' : 'Selecione os IDs a excluir. IPs primários e com NAT ficam protegidos.';
  };
  const free = button('secondary', 'Selecionar livres com outro IP vinculado', () => {
    selected.clear();
    groups.forEach(group => {
      if (group.records.some(record => !record.can_delete)) group.records.filter(record => record.can_delete).forEach(record => selected.add(record.id));
    });
    checks.forEach((input,id) => { input.checked = selected.has(id); });
    refresh();
  });
  const clear = button('secondary', 'Limpar seleção', () => {
    selected.clear();
    checks.forEach(input => { input.checked = false; });
    refresh();
  });
  filters.append(free, clear);
  groups.forEach(group => {
    const card = element('section', 'ip-group');
    card.append(element('h3', '', group.address + ' · VRF ' + group.vrf));
    group.records.forEach(record => {
      const row = element('div', 'ip-inventory-row');
      const input = element('input');
      input.type = 'checkbox';
      input.disabled = !record.can_delete && !record.can_delete_linked;
      input.setAttribute('aria-label', 'Excluir IP #' + record.id);
      input.onchange = () => {
        if (input.checked) selected.add(record.id);
        else selected.delete(record.id);
        refresh();
      };
      checks.set(record.id, input);
      const identity = element('div');
      identity.append(element('strong', '', '#' + record.id + ' · ' + record.address), element('span', 'object-context', [record.description,record.dns].filter(Boolean).join(' · ')));
      const device = element('div');
      if (record.device_id) {
        const link = element('a', 'detail-link', (record.device_name || 'Equipamento') + ' #' + record.device_id);
        link.href = netboxUrl.replace(/\/+$/, '') + '/' + record.device_type + '/' + record.device_id + '/';
        link.target = '_blank'; link.rel = 'noopener noreferrer';
        device.append(link);
      }
      if (record.interface_id) device.append(element('span', 'object-context', 'Interface #' + record.interface_id + ' · ' + (record.interface_name || '')));
      const state = element('div');
      state.append(element('strong', record.can_delete ? 'difference-new' : 'difference-old', record.binding));
      if (record.can_delete || record.can_delete_linked) {
        state.append(button('detail-button ip-remove', 'Excluir este registro', () => apply(record.can_delete ? 'delete' : 'delete_linked', [record.id])));
      }
      if (record.can_unlink) state.append(button('secondary', 'Desvincular interface', () => apply('unlink', [record.id])));
      else if (record.binding === 'Interface') state.append(element('span', 'object-context', 'A unicidade do IP impede desvincular.'));
      row.append(input, identity, device, state);
      card.append(row);
    });
    list.append(card);
  });
  const actions = element('div', 'review-actions');
  actions.append(remove, removeLinked);
  container.append(element('p', 'muted', 'Clique em Excluir este registro ao lado do equipamento. Para excluir vários, marque os registros e use os botões abaixo da lista.'), filters, list, summary, actions);
  refresh();
}

function renderDuplicateIPs(container, rows) {
  const deleteUrl = document.getElementById('report-script')?.dataset.deleteUrl;
  const list = element('div', 'vlan-batch-preview batch-matches');
  const selected = new Set();
  const choices = new Map();
  const checks = [];
  const actions = element('div', 'review-actions');
  const remove = button('secondary', 'Ver vínculos e excluir duplicados', () => openDuplicateInventory());
  const discard = button('secondary', '', () => {
    if (saving || stalePlan || !sameSelection() || !selected.size) return;
    if (confirm('Excluir ' + selected.size + ' registros do phpIPAM deste plano? Os IPs cadastrados no NetBox serão mantidos.')) {
      changeSelection([...selected], false);
    }
  });
  const associate = button('primary', '', () => {
    if (saving || stalePlan || !sameSelection() || !selected.size || [...selected].some(id => !choices.get(id))) return;
    if (!confirm('Associar ' + selected.size + ' IPs aos candidatos escolhidos, mantendo os dados do NetBox?')) return;
    selected.forEach(id => resolutions.set(id, {action:'reuse', candidate:choices.get(id), fields:[]}));
    saveSelection();
  });
  function refresh() {
    const missing = [...selected].filter(id => !choices.get(id)).length;
    discard.textContent = 'Excluir do plano (' + selected.size + ')';
    associate.textContent = 'Associar e manter dados do NetBox (' + selected.size + ')';
    discard.disabled = !selected.size;
    associate.disabled = !selected.size || missing > 0;
    remove.disabled = !deleteUrl?.endsWith('/duplicate-ips') || !plan.can_execute;
    status.className = 'muted';
    status.textContent = missing ? 'Escolha o candidato de cada IP selecionado para associar.' : '';
  }
  const status = element('p', 'muted');
  status.setAttribute('role', 'status');
  const selectAll = button('secondary', 'Selecionar todos', () => {
    checks.forEach(input => { input.checked = true; input.onchange(); });
  });
  rows.forEach(row => {
    const card = element('article', 'vlan-batch-item');
    const input = element('input');
    input.type = 'checkbox';
    input.setAttribute('aria-label', 'Selecionar ' + row.source_label + ' do phpIPAM #' + row.source_fields.ID);
    input.onchange = () => {
      if (input.checked) selected.add(row.row_id);
      else selected.delete(row.row_id);
      refresh();
    };
    checks.push(input);
    const names = element('div', 'vlan-batch-names');
    const select = element('select');
    const label = element('label', 'resolution-select', 'Registro a manter no NetBox');
    select.add(new Option('Escolha um candidato', ''));
    const candidates = element('div', 'ip-candidates');
    row.candidates.filter(candidate => candidate.can_update).forEach(candidate => {
      const device = candidate.device_id ? ' · ' + (candidate.device_name || 'Dispositivo') + ' #' + candidate.device_id : '';
      const link = candidate.interface_id ? device + ' · Interface ' + (candidate.interface_name || '') + ' #' + candidate.interface_id : ' · Sem interface';
      const state = candidate.has_nat ? 'NAT' : candidate.interface_id ? 'Vinculado' : 'Sem vínculo';
      const line = element('div', 'ip-candidate');
      line.append(element('strong', '', state + ' · NetBox #' + candidate.target_id), element('span', '', candidate.label + link));
      if (deleteUrl?.endsWith('/duplicate-ips') && !candidate.has_nat) {
        line.append(button('detail-button ip-remove', 'Revisar exclusão deste registro', () => openDuplicateInventory(candidate.target_id)));
      }
      candidates.append(line);
      select.add(new Option('NetBox #' + candidate.target_id + ' · ' + candidate.label + link, candidate.key));
    });
    const savedCandidate = resolutions.get(row.row_id)?.candidate;
    if (row.issue.code === 'ip_duplicate_write' && row.candidates.some(candidate => candidate.can_update && candidate.key === savedCandidate)) {
      select.value = savedCandidate;
      choices.set(row.row_id, savedCandidate);
      input.checked = true;
      selected.add(row.row_id);
    }
    select.onchange = () => {
      choices.set(row.row_id, select.value);
      input.checked = Boolean(select.value);
      input.onchange();
    };
    label.append(select);
    names.append(element('strong', '', row.target_label), element('span', 'object-context', 'phpIPAM #' + row.source_fields.ID + ' · VRF ' + row.target_fields.VRF), candidates, label);
    card.append(input, names, button('detail-button', 'Comparar registros →', () => openDetails(row.row_id)));
    list.append(card);
  });
  actions.append(discard, associate);
  if (deleteUrl) actions.append(remove);
  else container.append(element('p', 'notice error', 'Exporte as decisões antes de atualizar o servidor.'));
  container.append(selectAll, list, actions, status);
  refresh();
}

function groupedReviewQueue() {
  const queue = reportData.review.queue;
  const group = pendingRDGroup();
  const ids = new Set(group.map(({row}) => row.row_id));
  const first = queue.find(item => ids.has(item.row_id));
  const vlans = pendingVlanNames();
  const vlanIds = new Set(vlans.map(row => row.row_id));
  const firstVlan = queue.find(item => vlanIds.has(item.row_id));
  const dns = pendingDNSNames();
  const dnsIds = new Set(dns.map(row => row.row_id));
  const firstDNS = queue.find(item => dnsIds.has(item.row_id));
  const batches = new Map();
  const duplicates = duplicateIPs();
  duplicates.forEach((row, index) => batches.set(row.row_id, index ? [] : [{
    id:'duplicate-ips', kind:'Endereço IP', label:duplicates.length + ' IPs com múltiplos registros no NetBox',
    title:'Mesmo endereço na mesma VRF', hint:'O NetBox pode bloquear a atualização de IPs duplicados. Para reutilizar os candidatos já escolhidos, clique em Associar e manter dados do NetBox.', duplicates
  }]));
  for (const [id, items] of reviewCorrespondences()) {
    if (items.length < 2) continue;
    const {row, candidate, field} = items[0];
    const label = candidate.differences.find(change => change.field === field)?.label || 'Campos divergentes';
    items.forEach((item, index) => batches.set(item.row.row_id, index ? [] : [{
      id, kind:row.kind, label:items.length + ' objetos com correspondência única', title:label,
      hint:'Selecione os objetos e confira as alterações antes de salvar no plano.', matches:items
    }]));
  }
  return queue.flatMap(item => {
    if (batches.has(item.row_id)) return batches.get(item.row_id);
    if (dnsIds.has(item.row_id)) return item === firstDNS ? [{id:'dns-name-group', kind:'Endereço IP', label:dns.length + ' IPs com DNS incompatível',
      title:'Nomes DNS rejeitados pelo NetBox', hint:'Os nomes originais podem ser preservados nos comentários e o campo DNS pode ficar vazio. Corrija individualmente se houver um nome DNS real conhecido.', dnsGroup:dns}] : [];
    if (vlanIds.has(item.row_id)) return item === firstVlan ? [{id:'vlan-name-group', kind:'VLAN', label:vlans.length + ' VLANs com nome incompatível',
      title:'Nomes de VLAN acima do limite ou duplicados no grupo', hint:'Configure uma regra de composição ou use as sugestões de nomes únicos e confira os nomes finais. Você também pode abrir cada VLAN para corrigir individualmente.', vlanGroup:vlans}] : [];
    if (!ids.has(item.row_id)) return [item];
    return item === first ? [{id:'vrf-rd-group', kind:'VRF', label:group.length + ' VRFs com RD incompatível',
      title:'RD incompatível com o NetBox', hint:'Deixe o RD vazio em todas as VRFs abaixo. Cada valor original será incluído na descrição da respectiva VRF.', rdGroup:group}] : [];
  });
}

function pendingVlanNames() {
  return reportData.review.queue.flatMap(item => {
    const row = rowsById.get(item.row_id);
    return row?.kind === 'VLAN' && row.field_correction?.field === 'name' && !excluded.has(row.row_id) ? [row] : [];
  });
}

function pendingDNSNames() {
  return reportData.review.queue.flatMap(item => {
    const row = rowsById.get(item.row_id);
    return row?.kind === 'Endereço IP' && row.field_correction?.field === 'dns_name' && !excluded.has(row.row_id) ? [row] : [];
  });
}

function resolveDNSGroup() {
  if (!plan.preview || saving || stalePlan || !sameSelection()) return;
  const rows = pendingDNSNames();
  if (!rows.length || !confirm('Deixar o DNS vazio nos ' + rows.length + ' IPs selecionados com nome incompatível, preservando cada hostname original nos comentários?')) return;
  rows.forEach(row => {
    const decision = resolutions.get(row.row_id);
    resolutions.set(row.row_id, {...(decision || {action:'correct'}), corrections:{...(decision?.corrections || {}), dns_name:''}});
  });
  selectionError = '';
  updateSelectionBar();
  clearTimeout(saveTimer);
  saveTimer = setTimeout(saveSelection, 150);
}

function openDNSGroup() {
  reviewId = 'dns-name-group';
  if (dialog.open) dialog.close();
  renderReview();
  document.getElementById('review-workflow').scrollIntoView({behavior:'smooth', block:'start'});
}

function splitVlanName(original, separator) {
  return separator ? original.split(separator) : [original];
}

function composeVlanName(part, rule) {
  return rule.prefix + (rule.lowercase ? part.toLowerCase() : part) + rule.suffix;
}

function renderVlanBatch(container, rows) {
  const editor = element('div', 'vlan-name-tools');
  function textField(labelText, value, placeholder) {
    const label = element('label', 'resolution-select', labelText);
    const input = element('input');
    input.type = 'text'; input.value = value; input.placeholder = placeholder;
    label.append(input);
    return {label, input};
  }
  const separator = textField('Separador (split)', vlanBatchRule.separator, 'Ex.: |');
  const position = element('select');
  const positionLabel = element('label', 'resolution-select', 'Parte a utilizar em cada VLAN');
  positionLabel.append(position);
  const splitFields = element('div', 'vlan-name-split');
  splitFields.append(separator.label, positionLabel);
  const prefix = textField('Prefixo', vlanBatchRule.prefix, 'Ex.: EPG_');
  const suffix = textField('Sufixo', vlanBatchRule.suffix, 'Ex.: _EPG');
  const affixes = element('div', 'vlan-name-affixes'); affixes.append(prefix.label, suffix.label);
  const lowercase = element('input'); lowercase.type = 'checkbox'; lowercase.checked = vlanBatchRule.lowercase;
  const lowercaseLabel = element('label', 'vlan-name-lowercase');
  lowercaseLabel.append(lowercase, element('span', '', 'Converter a parte selecionada para minúsculas (lowercase)'));
  editor.append(element('h4', '', 'Regra para o lote'), splitFields, affixes, lowercaseLabel);
  const selectedRows = new Set(rows.map(row => row.row_id));
  let useSuggestions = vlanBatchRule.useSuggestions ?? rows.some(row => row.issue?.code === 'vlan_name_conflict');
  const preview = element('div', 'vlan-batch-preview');
  const summary = element('p', 'vlan-batch-summary'); summary.setAttribute('role', 'status');
  let validRows = [];
  const apply = button('primary vlan-batch-apply', 'Salvar VLANs selecionadas no plano', () => {
    if (saving || stalePlan || !sameSelection()) return;
    const chosen = validRows.filter(item => selectedRows.has(item.row.row_id) && !excluded.has(item.row.row_id));
    if (!chosen.length || !confirm('Salvar os nomes finais de ' + chosen.length + ' VLANs no plano de migração?')) return;
    chosen.forEach(({row, value}) => {
      const decision = resolutions.get(row.row_id);
      resolutions.set(row.row_id, {...(decision || {action:'correct'}), corrections:{...(decision?.corrections || {}), name:value}});
    });
    selectionError = '';
    updateSelectionBar();
    clearTimeout(saveTimer);
    saveTimer = setTimeout(saveSelection, 150);
  });
  function renderPreview() {
    vlanBatchRule = {separator:separator.input.value, position:position.value, prefix:prefix.input.value, suffix:suffix.input.value, lowercase:lowercase.checked, useSuggestions};
    preview.replaceChildren();
    validRows = [];
    rows.forEach(row => {
      const correction = row.field_correction;
      const parts = splitVlanName(correction.value, vlanBatchRule.separator);
      const index = vlanBatchRule.position === 'last' ? parts.length - 1 : Number(vlanBatchRule.position);
      const part = parts[index];
      const value = useSuggestions ? correction.suggestion : part === undefined ? '' : composeVlanName(part, vlanBatchRule).trim();
      const length = [...value].length;
      const valid = (useSuggestions || Boolean(part?.trim())) && length > 0 && length <= correction.limit;
      if (valid) validRows.push({row, value});
      const card = element('article', 'vlan-batch-item');
      const select = element('input'); select.type = 'checkbox'; select.checked = valid && selectedRows.has(row.row_id); select.disabled = !valid;
      select.setAttribute('aria-label', 'Incluir VLAN ' + row.source_label);
      select.addEventListener('change', () => { if (select.checked) selectedRows.add(row.row_id); else selectedRows.delete(row.row_id); updateSummary(); });
      const names = element('div', 'vlan-batch-names');
      names.append(element('span', 'object-context', 'VLAN ' + (row.source_fields.VID || '')), element('span', 'vlan-batch-original', correction.value),
        element('strong', valid ? 'difference-new' : 'difference-old', value || '—'),
        element('span', valid ? 'vlan-name-counter' : 'vlan-name-counter invalid', !useSuggestions && part === undefined ? 'Parte inexistente nesta VLAN' : !useSuggestions && !part.trim() ? 'Parte vazia' : length + ' / ' + correction.limit + ' caracteres' + (valid ? '' : ' · nome inválido')));
      card.append(select, names, button('detail-button', 'Corrigir individualmente →', () => openDetails(row.row_id)));
      preview.append(card);
    });
    updateSummary();
  }
  function updateSummary() {
    const count = validRows.filter(item => selectedRows.has(item.row.row_id)).length;
    summary.textContent = (useSuggestions ? 'Sugestões individuais · ' : 'Regra personalizada · ') + count + ' selecionadas para salvar · ' + (rows.length - validRows.length) + ' com resultado inválido';
    apply.dataset.valid = String(count > 0);
    apply.disabled = !count || saving || stalePlan || !sameSelection();
  }
  function updatePositions() {
    const desired = position.value || vlanBatchRule.position;
    const max = Math.max(...rows.map(row => splitVlanName(row.field_correction.value, separator.input.value).length));
    position.replaceChildren(new Option('Última parte', 'last'));
    for (let index = 0; index < max; index++) position.add(new Option('Parte ' + (index + 1), String(index)));
    position.value = desired === 'last' || Number(desired) < max ? desired : 'last';
    renderPreview();
  }
  separator.input.addEventListener('input', () => { useSuggestions = false; updatePositions(); });
  [position, prefix.input, suffix.input, lowercase].forEach(control => control.addEventListener(control === position || control === lowercase ? 'change' : 'input', () => { useSuggestions = false; renderPreview(); }));
  const selectionActions = element('div', 'vlan-batch-selection');
  selectionActions.append(button('secondary', 'Usar sugestões individuais', () => { useSuggestions = true; renderPreview(); }), button('secondary', 'Selecionar válidas', () => {
    validRows.forEach(({row}) => selectedRows.add(row.row_id));
    renderPreview();
  }), button('secondary', 'Limpar seleção', () => {
    selectedRows.clear();
    renderPreview();
  }));
  container.append(editor, selectionActions, preview, summary, apply);
  updatePositions();
}

function openVlanBatch(rule) {
  if (rule) vlanBatchRule = {...rule, useSuggestions:false};
  reviewId = 'vlan-name-group';
  if (dialog.open) dialog.close();
  renderReview();
  document.getElementById('review-workflow').scrollIntoView({behavior:'smooth', block:'start'});
}

function renderReview() {
  if (!plan.preview) return;
  const review = reportData.review;
  const queue = groupedReviewQueue();
  const container = document.getElementById('review-problem');
  const state = document.getElementById('review-state');
  const navigation = document.getElementById('review-navigation');
  container.replaceChildren();
  state.textContent = review.ready ? 'Revisão concluída' : numberFormat.format(queue.length) + ' problemas pendentes';
  state.classList.toggle('review-ready', review.ready);
  navigation.hidden = !queue.length;
  if (!queue.length) {
    container.append(element('p', 'review-success', review.ready ? 'Todos os conflitos selecionados foram tratados. A importação pode ser iniciada após conferir as alterações previstas.' : 'Ainda existem erros ou bloqueios na seleção. Consulte os objetos abaixo.'));
    return;
  }
  let position = queue.findIndex(item => item.id === reviewId);
  if (position < 0) position = 0;
  const item = queue[position];
  reviewId = item.id;
  document.getElementById('review-position').textContent = (position + 1) + ' de ' + queue.length;
  const previous = document.getElementById('review-prev');
  const next = document.getElementById('review-next');
  previous.disabled = position === 0;
  next.disabled = position === queue.length - 1;
  previous.onclick = () => { reviewId = queue[position - 1].id; renderReview(); };
  next.onclick = () => { reviewId = queue[position + 1].id; renderReview(); };
  container.append(element('span', 'object-type', item.kind), element('h4', 'review-title', item.label),
    element('strong', 'review-cause', item.title));
  if (item.message) container.append(element('p', 'review-message', item.message));
  container.append(element('p', 'review-hint', item.hint));
  const actions = element('div', 'review-actions');
  if (item.duplicates) {
    renderDuplicateIPs(container, item.duplicates);
  } else if (item.matches) {
    renderCorrespondences(container, item.matches);
  } else if (item.dnsGroup) {
    const list = element('div', 'dns-batch-list');
    item.dnsGroup.slice(0, 10).forEach(row => {
      const card = element('article', 'rd-group-item');
      card.append(button('root-name', row.source_label, () => openDetails(row.row_id)), element('p', 'rd-group-description', row.source_fields.DNS + ' → comentários'));
      list.append(card);
    });
    container.append(element('p', 'muted', 'Amostra de ' + Math.min(10, item.dnsGroup.length) + ' de ' + item.dnsGroup.length + ' IPs. Nenhum DNS novo será inventado.'), list);
    actions.append(button('primary dns-group-apply', 'Limpar DNS incompatível em ' + item.dnsGroup.length + ' IPs', resolveDNSGroup));
    actions.append(button('secondary', 'Ver todos os IPs afetados', () => {
      chooseCategory('Endereço IP', 'Erro'); issueFilter.value = 'invalid_dns'; filterReport();
    }));
  } else if (item.vlanGroup) {
    renderVlanBatch(container, item.vlanGroup);
  } else if (item.rdGroup) {
    const list = element('div', 'rd-group-list');
    const affected = new Set();
    item.rdGroup.forEach(({row, plannedDescription}) => {
      const dependents = reportData.impacts[row.row_id]?.caused || [];
      dependents.forEach(id => affected.add(id));
      const card = element('article', 'rd-group-item');
      const heading = element('div');
      heading.append(button('root-name', row.source_label, () => openDetails(row.row_id)), element('span', 'object-context', row.field_correction.value + ' → RD vazio'));
      card.append(heading, element('p', 'rd-group-description', plannedDescription));
      if (dependents.length) card.append(button('detail-button', numberFormat.format(dependents.length) + ' objetos afetados', () => showImpact(row.row_id, 'caused')));
      list.append(card);
    });
    container.append(element('p', 'muted', numberFormat.format(affected.size) + ' objetos dependentes com erro serão reavaliados.'), list);
    actions.append(button('primary rd-group-apply', 'Deixar RD vazio nas ' + item.rdGroup.length + ' VRFs', resolveRDGroup));
  } else if (item.mask_id) {
    const group = reportData.mask_conflicts.find(group => group.id === item.mask_id);
    container.append(element('p', 'muted', numberFormat.format(item.count) + ' IPs duplicados aguardam decisão.'));
    group.options.forEach(option => actions.append(button('secondary', 'Manter ' + option.prefix, () => chooseMask(group, option))));
    actions.append(button('secondary', 'Ver IPs afetados', () => showMaskGroup(group)));
  } else {
    const impact = reportData.impacts[item.row_id];
    const affected = impact?.caused || [];
    container.append(element('p', 'muted', numberFormat.format(affected.length) + ' objetos com erro devido a esta causa.'));
    if (impact?.groups.length) {
      const groups = element('div', 'review-impact');
      impact.groups.filter(group => group.caused).forEach(group => groups.append(button('issue-chip', group.kind + ' · ' + group.caused, () => showImpact(item.row_id, 'caused', group.kind))));
      container.append(groups);
    }
    actions.append(button('primary', 'Analisar e resolver', () => openDetails(item.row_id)));
    if (affected.length) actions.append(button('secondary', 'Ver objetos afetados', () => showImpact(item.row_id, 'caused')));
    actions.append(button('secondary', affected.length ? 'Descartar causa e dependentes' : 'Descartar objeto', () => {
      const ids = [item.row_id, ...affected].filter(id => rowsById.get(id)?.selectable && !excluded.has(id));
      if (ids.length && confirm('Descartar ' + ids.length + ' registros do plano? O impacto será recalculado.')) changeSelection(ids, false);
    }));
  }
  container.append(actions);
}

function renderRoots() {
  const section = document.getElementById('root-section');
  const body = document.getElementById('root-body');
  body.replaceChildren();
  const roots = reportData.roots || [];
  section.hidden = !roots.length;
  roots.forEach(root => {
    const tr = element('tr', 'root-row');
    const name = element('td');
    name.append(button('root-name', root.label, () => openDetails(root.row_id)), element('small', 'object-context', root.kind));
    tr.append(name, element('td', '', root.title));
    const affected = element('td');
    if (root.dependent_count) affected.append(button('count-link error-count', numberFormat.format(root.dependent_count), () => showImpact(root.row_id, 'caused')));
    else affected.textContent = '0';
    tr.append(affected, element('td', 'projected-count', numberFormat.format(root.count)));
    const action = element('td');
    action.append(button('detail-button', plan.preview ? 'Revisar →' : 'Detalhes →', () => openDetails(root.row_id)));
    tr.append(action);
    tr.addEventListener('click', event => { if (!event.target.closest('button')) openDetails(root.row_id); });
    body.append(tr);
  });
}

function cellWithObject(type, name, context, id) {
  const cell = element('td', 'object-cell');
  cell.append(element('span', 'object-type', type));
  cell.append(element('strong', 'object-name', name));
  const details = [id ? '#' + id : '', context].filter(Boolean).join(' · ');
  if (details) cell.append(element('span', 'object-context', details));
  return cell;
}

function renderRow(row) {
  const removed = excluded.has(row.row_id);
  const tr = element('tr', 'object-row' + (removed ? ' excluded-row' : ''));
  if (plan.preview) {
    const selection = element('td', 'selection-column');
    selection.append(checkbox(row.selectable ? [row.row_id] : [], 'Incluir ' + row.source_label));
    tr.append(selection);
  }
  tr.append(cellWithObject(row.source_type, row.source_label, row.source_context, row.source_fields.ID));
  tr.append(element('td', 'arrow-column', '→'));
  const destination = row.target_label === '—' && ['Erro', 'Bloqueado'].includes(row.status) ? 'Conversão pendente' : row.target_label;
  tr.append(cellWithObject(row.kind, destination, row.target_context, row.target_id));
  const state = element('td', 'status-cell');
  state.append(stateBadge(removed ? 'Descartado' : row.status));
  if (row.issue && !removed) {
    state.append(element('small', 'row-error', row.issue.title));
    state.append(element('small', 'row-reason', row.detail));
    const affected = reportData.impacts?.[row.row_id]?.caused?.length || 0;
    if (affected) state.append(button('impact-count', numberFormat.format(affected) + ' erros dependentes', () => showImpact(row.row_id, 'caused')));
  } else if (removed && row.previous_status) {
    state.append(element('small', 'row-reason', 'Antes: ' + (statusLabels[row.previous_status] || row.previous_status)));
  }
  tr.append(state);
  const actions = element('td', 'detail-action');
  actions.append(button('detail-button', 'Detalhes →', () => openDetails(row.row_id)));
  tr.append(actions);
  tr.addEventListener('click', event => {
    if (!event.target.closest('button, input, a')) openDetails(row.row_id);
  });
  return tr;
}

function filterReport(reset = true) {
  const query = normalize(searchFilter.value.trim());
  const kind = typeFilter.value;
  const customer = customerFilter.value;
  const status = statusFilter.value;
  const issue = issueFilter.value;
  const impacted = impactContext ? new Set(reportData.impacts?.[impactContext.rowId]?.[impactContext.mode] || []) : null;
  const maskGroup = (reportData.mask_conflicts || []).find(group => group.id === maskContext);
  const maskIds = maskGroup ? new Set(maskGroup.addresses.flatMap(address => address.variants.map(variant => variant.row_id))) : null;
  const impactBanner = document.getElementById('impact-filter');
  impactBanner.hidden = !impactContext && !maskGroup;
  if (impactContext) {
    const root = rowsById.get(impactContext.rowId);
    document.getElementById('impact-filter-label').textContent = (impactContext.mode === 'caused' ? 'Erros causados por ' : 'Objetos relacionados a ') + (root?.source_label || impactContext.rowId);
  }
  if (maskGroup) document.getElementById('impact-filter-label').textContent = 'IPs duplicados: ' + maskGroup.options.map(option => option.prefix).join(' ↔ ');
  filtered = searchable.filter(item => {
    const row = item.row;
    const displayStatus = excluded.has(row.row_id) ? 'Descartado' : row.status;
    return (!impacted || impacted.has(row.row_id)) && (!maskIds || maskIds.has(row.row_id)) && (kind === 'all' || row.kind === kind)
      && (customer === 'all' || String(row.customer_id) === customer)
      && (status === 'all' ? row.status !== 'Somente NetBox' : status === 'actions' ? ['Planejado', 'Vincular', 'Atualizar'].includes(displayStatus) : status === 'compatible' ? ['Existente', 'Associado'].includes(displayStatus) && row.existing_ids.length > 0 : displayStatus === status)
      && (issue === 'all' || (row.issue?.code === issue && ['Erro', 'Bloqueado'].includes(displayStatus)))
      && (!query || item.search.includes(query));
  }).map(item => item.row);
  if (reset) page = 1;
  renderSummary();
  renderMaskConflicts();
  renderPage();
}

function renderPage() {
  const size = Number(pageSize.value);
  const totalPages = Math.max(1, Math.ceil(filtered.length / size));
  page = Math.max(1, Math.min(page, totalPages));
  const start = (page - 1) * size;
  const end = Math.min(start + size, filtered.length);
  const visible = filtered.slice(start, end);
  body.replaceChildren();
  const fragment = document.createDocumentFragment();
  visible.forEach(row => fragment.append(renderRow(row)));
  if (!filtered.length) {
    const tr = element('tr');
    const td = element('td', 'empty-results', 'Nenhum registro corresponde aos filtros selecionados.');
    td.colSpan = plan.preview ? 6 : 5;
    tr.append(td);
    fragment.append(tr);
  }
  body.append(fragment);
  document.getElementById('report-range').textContent = filtered.length
    ? numberFormat.format(start + 1) + '–' + numberFormat.format(end) + ' de ' + numberFormat.format(filtered.length) + ' registros'
    : '0 registros';
  document.getElementById('report-page').textContent = page + ' / ' + totalPages;
  document.getElementById('report-prev').disabled = page <= 1;
  document.getElementById('report-next').disabled = page >= totalPages;
  document.getElementById('download').disabled = filtered.length === 0;
  if (plan.preview) {
    const ids = eligibleRows(visible);
    const selected = ids.filter(id => !excluded.has(id)).length;
    const selectPage = document.getElementById('select-page');
    selectPage.disabled = !ids.length;
    selectPage.checked = ids.length > 0 && selected === ids.length;
    selectPage.indeterminate = selected > 0 && selected < ids.length;
    selectPage.onchange = () => changeSelection(ids, selectPage.checked);
    const filteredIds = eligibleRows(filtered);
    const selectedFiltered = filteredIds.filter(id => !excluded.has(id)).length;
    document.getElementById('select-filtered').disabled = !filteredIds.length || selectedFiltered === filteredIds.length;
    document.getElementById('discard-filtered').disabled = !selectedFiltered;
    document.getElementById('update-filtered').disabled = !correspondenceGroups(filtered).size;
    document.getElementById('clear-resolutions').disabled = !filtered.some(row => resolutions.has(row.row_id));
    document.getElementById('filtered-selection').textContent = numberFormat.format(selectedFiltered) + ' de ' + numberFormat.format(filteredIds.length) + ' selecionados neste filtro';
  }
}

function comparisonColumn(title, fields, emptyMessage) {
  const column = element('section', 'comparison-column');
  column.append(element('h3', '', title));
  const entries = Object.entries(fields || {});
  if (entries.length) {
    const list = element('dl');
    entries.forEach(([label, value]) => {
      list.append(element('dt', '', label), element('dd', '', value));
    });
    column.append(list);
  } else column.append(element('p', 'muted', emptyMessage));
  return column;
}

function suggestedFields(row, candidate) {
  const conflict = candidate.differences.find(change => change.field === row.conflict_field);
  return conflict ? candidate.differences.filter(change => change.field === conflict.field || (change.field === 'tenant' && change.before === '—' && change.suggested)).map(change => change.field) : candidate.differences.filter(change => change.suggested).map(change => change.field);
}

function openFilteredBatch() {
  const groups = correspondenceGroups(filtered);
  if (!groups.size || saving || stalePlan || !sameSelection()) return;
  const modal = document.createElement('dialog');
  modal.className = 'object-dialog';
  const heading = element('div', 'dialog-heading');
  heading.append(element('h2', '', 'Revisar correspondências filtradas'), button('secondary', 'Fechar', () => modal.close()));
  const select = element('select');
  const label = element('label', 'resolution-select', 'Grupo de objetos');
  label.append(select);
  const content = element('div');
  for (const [id, items] of groups) {
    const {row, candidate, field} = items[0];
    const name = candidate.differences.find(change => change.field === field)?.label || 'Campos divergentes';
    select.add(new Option(row.kind + ' ? ' + name + ' (' + items.length + ')', id));
  }
  select.onchange = () => {
    content.replaceChildren();
    renderCorrespondences(content, groups.get(select.value));
  };
  modal.append(heading, label, content);
  document.body.append(modal);
  modal.addEventListener('close', () => modal.remove());
  select.onchange();
  modal.showModal();
}

function queueResolution(rowId, decision) {
  if (!plan.preview || stalePlan) return;
  if (decision) resolutions.set(rowId, {...decision, corrections: decision.corrections || resolutions.get(rowId)?.corrections || {}});
  else resolutions.delete(rowId);
  selectionError = '';
  updateSelectionBar();
  renderPage();
  if (dialog.open && detailRowId) openDetails(detailRowId, false);
  clearTimeout(saveTimer);
  saveTimer = setTimeout(saveSelection, 150);
}

function renderVlanNameTools(panel, correction, result, retainedValue) {
  const tools = element('div', 'vlan-name-tools');
  const splitLabel = element('label', 'resolution-select', 'Separador (split)');
  const separator = element('input');
  separator.type = 'text'; separator.placeholder = 'Ex.: |';
  separator.value = correction.value.includes('|') ? '|' : '';
  splitLabel.append(separator);
  const partLabel = element('label', 'resolution-select', 'Parte do nome original');
  const part = element('select');
  partLabel.append(part);
  const splitFields = element('div', 'vlan-name-split');
  splitFields.append(splitLabel, partLabel);
  const affixes = element('div', 'vlan-name-affixes');
  const prefixLabel = element('label', 'resolution-select', 'Prefixo');
  const prefix = element('input');
  prefix.type = 'text'; prefix.placeholder = 'Ex.: EPG_';
  prefixLabel.append(prefix);
  const suffixLabel = element('label', 'resolution-select', 'Sufixo');
  const suffix = element('input');
  suffix.type = 'text'; suffix.placeholder = 'Ex.: _EPG';
  suffixLabel.append(suffix);
  affixes.append(prefixLabel, suffixLabel);
  const lowercaseLabel = element('label', 'vlan-name-lowercase');
  const lowercase = element('input');
  lowercase.type = 'checkbox';
  lowercaseLabel.append(lowercase, element('span', '', 'Converter a parte selecionada para minúsculas (lowercase)'));
  tools.append(element('h4', '', 'Compor nome da VLAN'), splitFields, affixes, lowercaseLabel);
  panel.append(tools);

  let parts = [];
  function compose() {
    const selected = parts[Number(part.value)] || '';
    result.value = composeVlanName(selected, {prefix:prefix.value, suffix:suffix.value, lowercase:lowercase.checked});
    result.dispatchEvent(new Event('input'));
  }
  function splitName() {
    parts = splitVlanName(correction.value, separator.value);
    part.replaceChildren();
    parts.forEach((value, index) => {
      const label = 'Parte ' + (index + 1) + (index === parts.length - 1 && parts.length > 1 ? ' (última)' : '');
      part.add(new Option(label + ' — ' + (value || '[vazia]'), String(index)));
    });
    part.value = '0';
    compose();
  }
  separator.addEventListener('input', splitName);
  part.addEventListener('change', compose);
  prefix.addEventListener('input', compose);
  suffix.addEventListener('input', compose);
  lowercase.addEventListener('change', compose);
  splitName();
  if (retainedValue !== undefined) result.value = retainedValue;
  return () => ({separator:separator.value, position:Number(part.value) === parts.length - 1 ? 'last' : part.value,
    prefix:prefix.value, suffix:suffix.value, lowercase:lowercase.checked});
}

function renderResolution(row) {
  const panel = document.getElementById('object-dialog-resolution');
  panel.replaceChildren();
  const decision = resolutions.get(row.row_id);
  panel.hidden = !plan.preview || (!row.candidates?.length && !decision && !row.field_correction);
  if (panel.hidden) return;
  if (row.field_correction) {
    const correction = row.field_correction;
    const vlanName = row.kind === 'VLAN' && correction.field === 'name';
    panel.append(element('h3', '', 'Corrigir ' + correction.label + ' no plano'));
    panel.append(element('p', 'muted', 'Valor original (' + correction.value.length + ' caracteres): ' + correction.value));
    const label = element('label', 'resolution-select', (vlanName ? 'Nome final da VLAN' : 'Valor para o NetBox') + ' (até ' + correction.limit + ' caracteres)');
    const input = element('input');
    input.type = 'text';
    if (!vlanName) input.maxLength = correction.limit;
    input.value = decision?.corrections?.[correction.field] ?? correction.suggestion;
    const vlanRule = vlanName ? renderVlanNameTools(panel, correction, input, decision?.corrections?.name ?? (row.issue?.code === 'vlan_name_conflict' ? correction.suggestion : undefined)) : null;
    label.append(input); panel.append(label);
    if (correction.field === 'rd') panel.append(element('p', 'muted', 'Informe o RD no limite de 21 caracteres aceito pelo NetBox 4.1.10. Se ele ainda não estiver definido, use a opção Deixar RD sem valor. O RD original será preservado na descrição quando houver espaço.'));
    if (correction.field === 'name') panel.append(element('p', 'muted', 'Revise o nome sugerido. O nome completo original será preservado na descrição quando houver espaço.'));
    if (correction.field === 'dns_name') panel.append(element('p', 'muted', 'Informe um DNS válido ou deixe o campo vazio. O hostname original ficará nos comentários do IP.'));
    const validation = element('p', 'field-validation');
    validation.setAttribute('role', 'alert');
    validation.hidden = true;
    const saveCorrection = value => {
      if ([...value].length > correction.limit || (['name','slug'].includes(correction.field) && !value)) {
        validation.textContent = 'Informe um valor válido dentro do limite indicado.';
      } else {
        queueResolution(row.row_id, {...(decision || {action:'correct'}), corrections:{...(decision?.corrections || {}), [correction.field]:value}});
        return;
      }
      validation.hidden = false;
    };
    input.addEventListener('input', () => { validation.hidden = true; });
    const actions = element('div', 'field-correction-actions');
    const save = button('primary', 'Salvar correção no plano', () => saveCorrection(input.value.trim()));
    if (vlanName) {
      const counter = element('p', 'vlan-name-counter');
      counter.setAttribute('role', 'status');
      const validateName = () => {
        const length = [...input.value.trim()].length;
        const valid = length > 0 && length <= correction.limit;
        counter.textContent = length + ' / ' + correction.limit + ' caracteres · ' + (valid ? 'Nome válido' : length === 0 ? 'Informe um nome' : 'Excede o limite em ' + (length - correction.limit) + ' caracteres');
        counter.classList.toggle('invalid', !valid);
        input.setAttribute('aria-invalid', String(!valid));
        save.disabled = !valid;
      };
      panel.insertBefore(counter, label.nextSibling);
      input.addEventListener('input', validateName);
      validateName();
    }
    actions.append(save);
    if (vlanName && pendingVlanNames().some(item => item.row_id === row.row_id)) {
      actions.append(button('secondary', 'Aplicar esta regra em lote →', () => openVlanBatch(vlanRule())));
    }
    if (correction.field === 'dns_name') {
      actions.append(button('secondary', 'Deixar DNS vazio', () => saveCorrection('')));
      if (pendingDNSNames().length > 1) actions.append(button('secondary', 'Corrigir DNS em lote →', openDNSGroup));
    }
    if (correction.field === 'rd') {
      actions.append(button('secondary', 'Deixar RD sem valor', () => saveCorrection('')));
      const group = pendingRDGroup();
      if (group.length > 1 && group.some(item => item.row.row_id === row.row_id)) {
        actions.append(button('secondary rd-group-apply', 'Deixar RD vazio nas ' + group.length + ' VRFs', resolveRDGroup));
      }
    }
    panel.append(actions, validation);
  }
  if (row.candidates?.length) {
    panel.append(element('h3', '', 'Resolver correspondência'));
    panel.append(element('p', 'muted', 'Associe ao objeto correto ou escolha os campos que serão atualizados no NetBox. A decisão será aplicada após revisar e executar o plano.'));
  }
  if (decision) {
    const active = element('div', 'resolution-active');
    const correctionLabel = decision.corrections?.rd === '' ? 'RD sem valor no plano' : 'Correção preparada';
    active.append(element('strong', '', decision.action === 'reuse' ? 'Associação escolhida' : decision.action === 'correct' ? correctionLabel : 'Atualização preparada'),
                  button('detail-button', 'Remover resolução ×', () => queueResolution(row.row_id, null)));
    panel.append(active);
  }
  const feedback = element('div', 'resolution-feedback');
  feedback.id = 'resolution-save-status';
  feedback.setAttribute('role', 'status');
  panel.append(feedback);
  renderResolutionFeedback();
  if (!row.candidates?.length) return;
  const label = element('label', 'resolution-select', 'Objeto correspondente');
  const select = element('select');
  row.candidates.forEach(candidate => {
    const identity = candidate.target_id ? 'NetBox #' + candidate.target_id : 'Objeto do próprio plano';
    select.add(new Option(candidate.label + ' · ' + identity, candidate.key));
  });
  const preferred = row.resolved_candidate || decision?.candidate;
  if (row.candidates.some(candidate => candidate.key === preferred)) select.value = preferred;
  label.append(select);
  panel.append(label);
  const content = element('div', 'resolution-content');
  if (row.kind === 'Endereço IP' && duplicateIPs().some(item => item.row_id === row.row_id)) {
    panel.append(button('detail-button', 'Revisar IPs duplicados em lote →', () => {
      reviewId = 'duplicate-ips';
      dialog.close();
      renderReview();
      document.getElementById('review-workflow').scrollIntoView({block:'start'});
    }));
  }
  for (const [id, items] of reviewCorrespondences()) {
    if (items.length < 2 || !items.some(item => item.row.row_id === row.row_id)) continue;
    panel.append(button('detail-button', 'Revisar ' + items.length + ' objetos em lote →', () => {
      reviewId = id;
      dialog.close();
      renderReview();
      document.getElementById('review-workflow').scrollIntoView({block:'start'});
    }));
  }
  panel.append(content);
  function renderCandidate() {
    const candidate = row.candidates.find(item => item.key === select.value);
    if (!candidate) return;
    content.replaceChildren();
    if (candidate.target_id) {
      const link = element('a', 'detail-link candidate-link', 'Ver candidato no NetBox ↗');
      link.href = netboxUrl.replace(/\/+$/, '') + '/' + reportData.endpoints[row.kind] + '/' + candidate.target_id + '/';
      link.target = '_blank'; link.rel = 'noopener noreferrer';
      content.append(link);
      if (row.kind === 'Endereço IP' && row.candidates.filter(item => item.can_update).length > 1 &&
          document.getElementById('report-script')?.dataset.deleteUrl?.endsWith('/duplicate-ips')) {
        const equipment = candidate.device_name || (candidate.device_id ? 'Equipamento #' + candidate.device_id : 'Sem equipamento');
        content.append(element('p', 'muted', equipment + (candidate.interface_name ? ' · Interface ' + candidate.interface_name : '')));
        if (!candidate.has_nat) content.append(button('detail-button ip-remove', 'Revisar exclusão deste registro', () => {
          dialog.close();
          openDuplicateInventory(candidate.target_id);
        }));
      }
    }
    const differences = candidate.differences;
    let refreshUpdate;
    const selected = new Set(decision?.action === 'update' && (decision.candidate === candidate.key || row.resolved_candidate === candidate.key) ? decision.fields : suggestedFields(row, candidate));
    const nameChange = differences.find(change => change.field === 'name');
    if (candidate.can_update && nameChange) {
      const shortcut = element('div', 'name-correction');
      const comparison = element('div', 'name-correction-values');
      const current = element('div');
      current.append(element('span', 'object-type', 'Nome atual no NetBox'), element('strong', 'difference-old', nameChange.before));
      const desired = element('div');
      desired.append(element('span', 'object-type', 'Nome conforme phpIPAM'), element('strong', 'difference-new', nameChange.after));
      comparison.append(current, element('span', 'name-correction-arrow', '→'), desired);
      const nameOnly = decision?.action === 'update' && decision.candidate === candidate.key && decision.fields.length === 1 && decision.fields.includes('name');
      const action = button('primary', nameOnly ? 'Nome selecionado para atualizar' : 'Atualizar somente o nome conforme phpIPAM', () => {
        queueResolution(row.row_id, {action:'update', candidate:candidate.key, fields:['name']});
      });
      action.disabled = Boolean(nameOnly && !selectionError) || excluded.has(row.row_id) || stalePlan;
      shortcut.append(comparison, action, element('p', 'muted', 'Atualiza o nome do objeto existente durante a migração. Os demais campos e vínculos são preservados.'));
      content.append(shortcut);
    }
    if (differences.length) {
      const table = element('table', 'resolution-differences');
      const head = element('thead'); const header = element('tr');
      ['Atualizar', 'Campo', 'NetBox atual / previsto', 'Valor do phpIPAM'].forEach(title => header.append(element('th', '', title)));
      head.append(header); table.append(head);
      const tbody = element('tbody');
      differences.forEach(change => {
        const tr = element('tr', change.field === row.conflict_field ? 'conflict-field' : '');
        const choice = element('td', 'selection-column');
        const input = element('input', 'plan-checkbox');
        input.type = 'checkbox'; input.checked = selected.has(change.field); input.disabled = !candidate.can_update;
        input.setAttribute('aria-label', 'Atualizar ' + change.label);
        input.addEventListener('change', () => {
          if (input.checked) selected.add(change.field); else selected.delete(change.field);
          refreshUpdate();
        });
        choice.append(input);
        tr.append(choice, element('td', '', change.label), element('td', 'difference-old', change.before), element('td', 'difference-new', change.after));
        tbody.append(tr);
      });
      table.append(tbody);
      content.append(table);
    } else content.append(element('p', 'muted', 'Os campos comparados já correspondem.'));
    const actions = element('div', 'resolution-actions');
    const reuse = button('secondary', candidate.can_update ? 'Associar e manter dados do NetBox' : 'Reutilizar objeto do plano', () => queueResolution(row.row_id, {action:'reuse', candidate:candidate.key, fields:[]}));
    actions.append(reuse);
    if (candidate.can_update && differences.length) {
      const update = button('primary', '', () => queueResolution(row.row_id, {action:'update',candidate:candidate.key,fields:[...selected]}));
      const summary = element('p', 'muted');
      summary.setAttribute('role', 'status');
      refreshUpdate = () => {
        const fields = differences.filter(change => selected.has(change.field)).map(change => change.label);
        update.disabled = !fields.length;
        update.textContent = fields.length === 1 ? 'Atualizar ' + fields[0] + ' no NetBox' : 'Atualizar campos no NetBox (' + fields.length + ')';
        summary.textContent = fields.length ? 'Na migração, o NetBox receberá os valores do phpIPAM para ' + fields.join(', ') + '.' : 'Marque os campos que deseja atualizar ou associe mantendo os dados atuais.';
        if ((selected.has('dns_name') && decision?.corrections?.dns_name !== undefined) ||
            (row.kind === 'VLAN' && selected.has('name') && decision?.corrections?.name !== undefined)) {
          summary.textContent += ' A correção também pode preservar o valor original nos comentários.';
        }
      };
      refreshUpdate();
      content.append(summary);
      actions.append(update);
    }
    content.append(actions);
    if (!candidate.can_update) content.append(element('p', 'muted', 'Este objeto pertence ao próprio plano. A associação reutiliza a criação prevista.'));
  }
  select.addEventListener('change', renderCandidate);
  renderCandidate();
}

function renderImpact(row) {
  const panel = document.getElementById('object-dialog-impact');
  panel.replaceChildren();
  const impact = reportData.impacts?.[row.row_id];
  panel.hidden = !impact?.related.length;
  if (panel.hidden) return;
  panel.append(element('h3', '', 'Objetos impactados e relacionados'));
  const headline = element('div', 'impact-actions');
  headline.append(button('secondary', numberFormat.format(impact.caused.length) + ' erros dependentes', () => showImpact(row.row_id, 'caused')),
                  button('secondary', numberFormat.format(impact.related.length) + ' objetos relacionados', () => showImpact(row.row_id, 'related')));
  panel.append(headline);
  const list = element('ul', 'impact-groups');
  impact.groups.forEach(group => {
    const item = element('li');
    item.append(element('strong', '', group.kind), button('detail-button', numberFormat.format(group.related) + ' relacionados', () => showImpact(row.row_id, 'related', group.kind)));
    if (group.caused) item.append(button('count-link error-count', numberFormat.format(group.caused) + ' erros', () => showImpact(row.row_id, 'caused', group.kind)));
    list.append(item);
  });
  panel.append(list);
}

function openDetails(rowId, remember = true) {
  const row = rowsById.get(rowId);
  if (!row) return;
  if (remember && dialog.open && detailRowId !== rowId) detailHistory.push(detailRowId);
  detailRowId = rowId;
  document.getElementById('object-dialog-back').hidden = detailHistory.length === 0;
  document.getElementById('object-dialog-type').textContent = row.source_type + ' → ' + row.kind;
  document.getElementById('object-dialog-title').textContent = row.target_label === '—' ? row.source_label : row.target_label;
  document.getElementById('object-dialog-message').textContent = row.detail || (statusLabels[row.status] || row.status);
  const issuePanel = document.getElementById('object-dialog-issue');
  issuePanel.replaceChildren();
  issuePanel.hidden = !row.issue;
  if (row.issue) {
    issuePanel.append(element('h3', '', row.issue.title), element('p', '', row.issue.message));
    if (row.issue.dependency_reason) issuePanel.append(element('p', 'muted', 'Causa na dependência: ' + row.issue.dependency_reason));
    issuePanel.append(element('strong', '', 'Como corrigir'), element('p', '', row.issue.hint));
    if (rowsById.has(row.issue.dependency)) issuePanel.append(button('detail-button', 'Abrir dependência responsável →', () => openDetails(row.issue.dependency)));
    if (row.root_cause && row.root_cause !== row.row_id && row.root_cause !== row.issue.dependency) {
      const root = rowsById.get(row.root_cause);
      if (root) issuePanel.append(button('detail-button root-cause-link', 'Abrir causa-raiz: ' + root.source_label + ' →', () => openDetails(root.row_id)));
    }
  }
  renderImpact(row);
  renderResolution(row);
  const dependencyPanel = document.getElementById('object-dialog-dependencies');
  dependencyPanel.replaceChildren();
  dependencyPanel.hidden = !row.dependencies?.length;
  if (row.dependencies?.length) {
    dependencyPanel.append(element('h3', '', 'Dependências deste objeto'));
    const list = element('ul', 'dependency-list');
    row.dependencies.forEach(dependency => {
      const parent = rowsById.get(dependency.row_id);
      const item = element('li');
      const title = dependency.kind + ' #' + dependency.source_id + (parent ? ' · ' + parent.source_label : '');
      if (parent) {
        item.append(button('dependency-link', title, () => openDetails(parent.row_id)));
        item.append(stateBadge(excluded.has(parent.row_id) ? 'Descartado' : parent.status));
      } else {
        item.append(element('span', '', title), stateBadge('Erro'));
      }
      list.append(item);
    });
    dependencyPanel.append(list);
  }
  const container = document.getElementById('object-dialog-fields');
  container.replaceChildren();
  if (row.status !== 'Somente NetBox') {
    container.append(comparisonColumn('phpIPAM · Original', row.source_fields, 'Dados de origem indisponíveis.'));
    container.append(comparisonColumn('NetBox · Valores convertidos da origem', row.target_fields, 'Conversão pendente ou objeto ignorado.'));
  }
  if (Object.keys(row.actual_fields || {}).length) {
    container.append(comparisonColumn(row.target_id ? 'NetBox · Dados registrados' : 'NetBox · Objeto previsto no plano', row.actual_fields, ''));
  }
  const link = document.getElementById('object-netbox-link');
  link.hidden = !row.target_id;
  if (row.target_id) link.href = netboxUrl.replace(/\/+$/, '') + '/' + reportData.endpoints[row.kind] + '/' + row.target_id + '/';
  const selection = document.getElementById('dialog-selection');
  if (selection) {
    selection.hidden = !row.selectable;
    selection.textContent = excluded.has(rowId) ? 'Incluir objeto na migração' : 'Descartar objeto';
    selection.onclick = () => changeSelection([rowId], excluded.has(rowId));
  }
  if (!dialog.open) dialog.showModal();
}

function comparableResolution(value) {
  return value ? JSON.stringify([value.action, value.candidate, [...(value.fields || [])].sort(), Object.entries(value.corrections || {}).sort()]) : '';
}

function sameSelection() {
  return excluded.size === savedExcluded.size && [...excluded].every(id => savedExcluded.has(id))
    && resolutions.size === savedResolutions.size && [...resolutions].every(([id,resolution]) => savedResolutions.has(id) && comparableResolution(resolution) === comparableResolution(savedResolutions.get(id)));
}

function renderAutomaticSummary() {
  const summary = document.getElementById('automatic-summary');
  if (!summary) return;
  const labels = {dns:'DNS preservados em comentários', vlan_duplicate:'nomes únicos de VLAN', vrf_rd:'RDs preservados na descrição', vlan_length:'nomes de VLAN ajustados', ip_duplicate_reuse:'IPs associados ao candidato escolhido'};
  const counts = Object.entries(reportData.automatic || {}).filter(([,count]) => count);
  summary.textContent = counts.length ? 'Última execução: ' + counts.map(([rule,count]) => numberFormat.format(count) + ' ' + labels[rule]).join(' · ') : 'Nenhuma correção automática aplicada nesta execução. Selecione as regras nas configurações da simulação.';
}

function renderResolutionFeedback() {
  const feedback = document.getElementById('resolution-save-status');
  if (!feedback) return;
  feedback.replaceChildren();
  feedback.classList.toggle('selection-error', Boolean(selectionError));
  const row = rowsById.get(detailRowId);
  if (selectionError) {
    feedback.append(element('span', '', selectionError), button('secondary', stalePlan ? 'Recarregar plano' : 'Tentar novamente', () => stalePlan ? window.location.reload() : saveSelection()));
  } else if (saving || !sameSelection()) {
    feedback.append(element('span', '', 'Salvando decisão e recalculando dependências…'));
  } else if (row?.status === 'Atualizar' && row.update_changes?.length) {
    const fields = row.update_changes.map(change => change.label + ' → ' + change.after).join(' · ');
    feedback.append(element('strong', '', 'Atualização salva no plano'), element('span', '', fields));
  } else if (resolutions.has(detailRowId)) {
    feedback.append(element('span', '', row?.status === 'Erro' || row?.status === 'Bloqueado' ? 'Decisão salva. Ainda há uma pendência neste objeto.' : 'Decisão salva no plano.'));
  }
  feedback.hidden = !feedback.childElementCount;
}

function updateSelectionBar() {
  if (!plan.preview) return;
  const pending = saving || !sameSelection() || pendingAutomaticRules !== null;
  document.getElementById('selected-total').textContent = numberFormat.format(reportData.totals.selectable - excluded.size);
  document.getElementById('discarded-total').textContent = numberFormat.format(excluded.size);
  const status = document.getElementById('selection-status');
  status.textContent = selectionError || (pending ? 'Recalculando dependências…' : (reportData.review.ready ? 'Revisão concluída' : 'Revisão pendente · importação bloqueada'));
  status.classList.toggle('selection-error', Boolean(selectionError));
  const retry = document.getElementById('selection-retry');
  retry.hidden = !selectionError;
  retry.textContent = stalePlan ? 'Recarregar plano' : 'Tentar novamente';
  document.getElementById('select-all').disabled = excluded.size === 0;
  document.getElementById('discard-all').disabled = excluded.size === reportData.totals.selectable;
  previewButton.disabled = legacyReport || pending || stalePlan;
  restoreButton.disabled = !restoreAvailable || pending || stalePlan;
  executeButton.disabled = legacyReport || !plan.can_execute || !reportData.review.ready || document.getElementById('migration').dataset.connectionDirty === 'true'
    || pending || Boolean(selectionError) || !(reportData.totals.create || reportData.totals.links || reportData.totals.updates);
  executeButton.dataset.confirmation = 'Criar ' + numberFormat.format(reportData.totals.create)
    + ' objetos e vincular ' + numberFormat.format(reportData.totals.links)
    + ' objetos e atualizar ' + numberFormat.format(reportData.totals.updates) + ' registros existentes. Descartados: ' + numberFormat.format(reportData.totals.discarded)
    + '. Erros e bloqueios: ' + numberFormat.format(reportData.totals.errors + reportData.totals.blocked) + '.';
  renderResolutionFeedback();
  document.querySelectorAll('.rd-group-apply').forEach(control => { control.disabled = pending || stalePlan; });
  document.querySelectorAll('.dns-group-apply').forEach(control => { control.disabled = pending || stalePlan; });
  document.querySelectorAll('.vlan-batch-apply').forEach(control => { control.disabled = pending || stalePlan || control.dataset.valid !== 'true'; });
  const automatic = document.getElementById('apply-automatic-rules');
  if (automatic) automatic.disabled = pending || stalePlan;
}

function changeSelection(ids, include) {
  if (!plan.preview || stalePlan || !ids.length) return;
  ids.forEach(id => include ? excluded.delete(id) : excluded.add(id));
  selectionError = '';
  filterReport(false);
  if (dialog.open && detailRowId) openDetails(detailRowId, false);
  updateSelectionBar();
  clearTimeout(saveTimer);
  saveTimer = setTimeout(saveSelection, 220);
}

async function saveSelection() {
  if (saving || stalePlan) { updateSelectionBar(); return; }
  if (sameSelection() && pendingAutomaticRules === null) { importingDecisions = false; updateSelectionBar(); return; }
  saving = true;
  selectionError = '';
  updateSelectionBar();
  const sentResolutions = new Map(resolutions);
  const automaticRules = pendingAutomaticRules;
  try {
    const response = await fetch(plan.selection_url, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({plan_id: plan.plan_id, revision: plan.revision, csrf: plan.csrf, excluded: [...excluded], resolutions: Object.fromEntries(sentResolutions), import_decisions:importingDecisions, automatic_rules:automaticRules})
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok) {
      stalePlan = response.status === 409 || response.status === 403;
      throw new Error(result.error || (stalePlan ? 'A sessão do plano mudou. Recarregue a página.' : 'Falha ao atualizar a seleção.'));
    }
    result.removed.forEach(id => rowsById.delete(id));
    result.changes.forEach(row => rowsById.set(row.row_id, row));
    reportData.summary = result.summary;
    reportData.totals = result.totals;
    reportData.issues = result.issues;
    reportData.impacts = result.impacts;
    reportData.roots = result.roots;
    reportData.mask_conflicts = result.mask_conflicts || [];
    reportData.review = result.review;
    reportData.automatic = result.automatic;
    plan.revision = result.revision;
    document.querySelector('[name=selection_revision]').value = result.revision;
    savedExcluded = new Set(result.excluded);
    savedResolutions = new Map(Object.entries(result.resolutions || {}));
    savedResolutions.forEach((decision, id) => {
      if (comparableResolution(resolutions.get(id)) === comparableResolution(sentResolutions.get(id))) resolutions.set(id, decision);
    });
    if (automaticRules !== null) pendingAutomaticRules = null;
    importingDecisions = false;
    rebuildSearch();
    renderIssues();
    renderRoots();
    renderReview();
    renderAutomaticSummary();
    filterReport(false);
    if (dialog.open && detailRowId) openDetails(detailRowId, false);
  } catch (error) {
    selectionError = error.message || 'Falha ao atualizar a seleção.';
  } finally {
    saving = false;
    updateSelectionBar();
    if (!sameSelection() && !selectionError) saveSelection();
  }
}

[typeFilter, customerFilter, statusFilter, issueFilter].forEach(input => input.addEventListener('change', () => filterReport()));
searchFilter.addEventListener('input', () => filterReport());
pageSize.addEventListener('change', () => { page = 1; renderPage(); });
document.getElementById('report-prev').addEventListener('click', () => { page--; renderPage(); });
document.getElementById('report-next').addEventListener('click', () => { page++; renderPage(); });
document.getElementById('report-clear').addEventListener('click', () => {
  impactContext = null;
  maskContext = null;
  typeFilter.value = 'all';
  customerFilter.value = 'all';
  statusFilter.value = 'all';
  issueFilter.value = 'all';
  searchFilter.value = '';
  filterReport();
});
document.getElementById('clear-impact').addEventListener('click', () => { impactContext = null; maskContext = null; filterReport(); });
document.getElementById('object-dialog-close').addEventListener('click', () => dialog.close());
dialog.addEventListener('close', () => { detailHistory = []; detailRowId = null; });
document.getElementById('object-dialog-back').addEventListener('click', () => {
  if (detailHistory.length) openDetails(detailHistory.pop(), false);
});
if (plan.preview) {
  const automatic = document.getElementById('apply-automatic-rules');
  if (automatic) {
    automatic.addEventListener('click', () => {
      const rules = [...document.querySelectorAll('#migration [name=automatic_rules]:checked')].map(input => input.value);
      const prompt = rules.length ? 'Aplicar as regras selecionadas ao plano e recalcular todos os objetos dependentes?' : 'Desativar as regras automáticas nas próximas revisões? As decisões atuais ficam registradas no plano.';
      if (!confirm(prompt)) return;
      pendingAutomaticRules = rules;
      saveSelection();
    });
    document.querySelectorAll('#migration [name=automatic_rules]').forEach(input => input.addEventListener('change', updateSelectionBar));
  }
  document.getElementById('dialog-review').addEventListener('click', () => {
    dialog.close();
    document.getElementById('review-workflow').scrollIntoView({behavior:'smooth',block:'start'});
  });
  document.getElementById('select-all').addEventListener('click', () => changeSelection(eligibleRows([...rowsById.values()]), true));
  document.getElementById('discard-all').addEventListener('click', () => changeSelection(eligibleRows([...rowsById.values()]), false));
  document.getElementById('select-filtered').addEventListener('click', () => changeSelection(eligibleRows(filtered), true));
  document.getElementById('discard-filtered').addEventListener('click', () => changeSelection(eligibleRows(filtered), false));
  document.getElementById('update-filtered').addEventListener('click', openFilteredBatch);
  document.getElementById('clear-resolutions').addEventListener('click', () => {
    filtered.forEach(row => resolutions.delete(row.row_id));
    selectionError = '';
    updateSelectionBar();
    clearTimeout(saveTimer);
    saveTimer = setTimeout(saveSelection, 150);
  });
  document.getElementById('selection-retry').addEventListener('click', () => {
    if (stalePlan) window.location.reload();
    else saveSelection();
  });
}

function csvCell(value) {
  let text = String(value ?? '').trim();
  if (/^[=+@\-]/.test(text)) text = "'" + text;
  return '"' + text.replaceAll('"', '""') + '"';
}

function decisionFile() {
  const rows = [...rowsById.values()].filter(row => row.selectable);
  const connection = ['php_url', 'php_app', 'netbox_url'].map(name => [name, document.querySelector('#migration [name=' + name + ']').value]);
  return {version:1, connection:Object.fromEntries(connection),
    excluded:plan.preview ? [...savedExcluded] : rows.filter(row => row.status === 'Descartado').map(row => row.row_id),
    resolutions:plan.preview ? Object.fromEntries(savedResolutions) : Object.fromEntries(rows.filter(row => row.resolution).map(row => [row.row_id, row.resolution]))};
}

function downloadDecisions() {
  const url = URL.createObjectURL(new Blob([JSON.stringify(decisionFile(), null, 2)], {type:'application/json'}));
  const anchor = document.createElement('a'); anchor.href = url; anchor.download = 'decisoes-migracao-ipam.json'; anchor.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function reapplyDecisions(data) {
  const current = decisionFile();
  if (data.version !== 1 || !Array.isArray(data.excluded) || !data.resolutions || typeof data.resolutions !== 'object'
      || Object.keys(current.connection).some(key => data.connection?.[key] !== current.connection[key])) {
    throw Error('As decisões não correspondem às conexões atuais.');
  }
  if (saving || stalePlan || !sameSelection()) throw Error('Aguarde o salvamento da seleção atual.');
  if (!confirm('Reaplicar as decisões e executar as regras automáticas selecionadas?')) return false;
  const available = new Set([...rowsById.values()].filter(row => row.selectable).map(row => row.row_id));
  excluded = new Set(data.excluded.filter(id => available.has(id)));
  resolutions = new Map(Object.entries(data.resolutions).filter(([id]) => available.has(id)));
  importingDecisions = true;
  pendingAutomaticRules = [...document.querySelectorAll('#migration [name=automatic_rules]:checked')].map(input => input.value);
  selectionError = '';
  await saveSelection();
  return !selectionError;
}

function installDecisionExport() {
  const header = document.querySelector('.results-head');
  if (!header) return;
  header.append(button('secondary', 'Exportar decisões', downloadDecisions));
  if (plan.preview && document.getElementById('report-script')?.dataset.deleteUrl === '/delete-duplicate-ips') {
    const notice = element('div', 'notice', 'Exporte suas decisões antes de atualizar o servidor.');
    try {
      sessionStorage.setItem('ipam-transferred-plan', JSON.stringify(decisionFile()));
      notice.textContent = 'Decisões salvas nesta aba. Após a atualização, faça uma nova simulação e clique em Reaplicar decisões salvas.';
    } catch {
      notice.append(button('secondary', 'Exportar decisões', downloadDecisions));
    }
    const transfer = button('primary', 'Abrir versão atualizada com estas decisões', () => {
      const origin = 'http://127.0.0.1:5000';
      const destination = window.open(origin + '/#receber-plano', '_blank');
      if (!destination) {
        notice.textContent = 'O navegador bloqueou a nova aba. Use Exportar decisões e abra http://127.0.0.1:5000/.';
        return;
      }
      const receive = event => {
        if (event.origin !== origin || event.source !== destination || event.data !== 'ipam-ready') return;
        destination.postMessage({type:'ipam-decisions', data:decisionFile()}, origin);
        window.removeEventListener('message', receive);
      };
      window.addEventListener('message', receive);
      setTimeout(() => window.removeEventListener('message', receive), 30000);
    });
    notice.append(transfer);
    header.after(notice);
    document.querySelector('.configuration-area').before(notice);
  }
  if (plan.preview && document.getElementById('report-script')?.dataset.deleteUrl?.endsWith('/duplicate-ips')) {
    header.append(button('secondary', 'Inventário de IPs duplicados', () => openDuplicateInventory()));
  }
  if (legacyReport) {
    const notice = element('div', 'notice error', 'Relatório da versão anterior. Exporte as decisões para preservar o plano antes da atualização.');
    try {
      sessionStorage.setItem('ipam-transferred-plan', JSON.stringify(decisionFile()));
      notice.textContent = 'Decisões salvas nesta aba. Após a atualização, abra esta mesma página e faça uma nova simulação.';
    } catch {
      notice.append(button('secondary', 'Exportar decisões', downloadDecisions));
    }
    document.querySelector('.configuration-area').before(notice);
    previewButton.disabled = true;
    document.getElementById('migration').addEventListener('submit', event => {
      event.preventDefault();
      event.stopImmediatePropagation();
    }, true);
    return;
  }
  if (plan.preview) {
    const input = element('input'); input.type = 'file'; input.accept = '.json,application/json'; input.hidden = true;
    input.addEventListener('change', async () => {
      if (!input.files.length) return;
      try {
        await reapplyDecisions(JSON.parse(await input.files[0].text()));
      } catch (error) { selectionError = error.message || 'Não foi possível carregar as decisões.'; updateSelectionBar(); }
      finally { input.value = ''; }
    });
    header.append(button('secondary', 'Importar decisões', () => input.click()), input);
    const transfer = sessionStorage.getItem('ipam-transferred-plan');
    if (transfer) {
      const apply = button('primary', 'Reaplicar decisões salvas', async () => {
        try {
          if (await reapplyDecisions(JSON.parse(transfer))) {
            sessionStorage.removeItem('ipam-transferred-plan');
            apply.remove();
          }
        } catch (error) { selectionError = error.message; updateSelectionBar(); }
      });
      header.append(apply);
    }
  }
}

document.getElementById('download').addEventListener('click', () => {
  const columns = ['Tipo phpIPAM', 'Objeto phpIPAM', 'ID phpIPAM', 'Tipo NetBox', 'Objeto NetBox',
    'ID NetBox', 'Seleção', 'Situação', 'Motivo', 'Como corrigir', 'Dependências', 'Campos originais',
    'Conversão prevista', 'Dados atuais no NetBox'];
  const records = filtered.map(row => [
    row.source_type, row.source_label, row.source_fields.ID, row.kind, row.target_label,
    row.target_id, row.selectable ? (excluded.has(row.row_id) ? 'Descartado' : 'Incluído') : '',
    statusLabels[excluded.has(row.row_id) ? 'Descartado' : row.status] || row.status, row.detail,
    row.issue?.hint, row.dependencies?.map(dependency => dependency.kind + ' #' + dependency.source_id).join(' / '),
    fieldText(row.source_fields), fieldText(row.target_fields), fieldText(row.actual_fields)
  ]);
  const csv = [columns, ...records].map(record => record.map(csvCell).join(';')).join('\r\n');
  const url = URL.createObjectURL(new Blob(['\ufeff', csv], { type: 'text/csv;charset=utf-8' }));
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = 'relatorio-ipam.csv';
  anchor.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});

rebuildSearch();
installDecisionExport();
renderAutomaticSummary();
renderIssues();
renderRoots();
renderReview();
filterReport();
updateSelectionBar();
