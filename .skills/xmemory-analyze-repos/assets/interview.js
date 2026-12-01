'use strict';
(() => {
  const dataNode = document.getElementById('interview-data');
  const config = JSON.parse(dataNode.textContent);
  let state = structuredClone(config.interview);
  const byId = id => document.getElementById(id);
  const storageKey = 'repository-discovery-interview:' + config.run_path;
  // Every proposal starts as Keep. Which ones the maintainer actually touched is remembered beside the draft,
  // outside the interview data, so the page can tell a default from a decision without changing the data format.
  // A live session hands over what it saved; otherwise this browser's own record is used.
  let touched = config.touched || {};
  if (!config.touched) try { touched = JSON.parse(localStorage.getItem(storageKey + ':touched') || '{}'); } catch { touched = {}; }
  function touch(q, ids) {
    touched[q.id] = Array.from(new Set([...(touched[q.id] || []), ...ids]));
    try { localStorage.setItem(storageKey + ':touched', JSON.stringify(touched)); } catch {}
  }
  function isTouched(q, id) { return (touched[q.id] || []).includes(id); }
  function applyDefaults() {
    for (const q of state.questions) {
      if (q.kind !== 'memory-category') continue;
      q.memory_decisions = q.memory_decisions || {};
      // A decision already in the data (an earlier handoff reconciled into the run) is a decision, not a default.
      touch(q, (q.memory_ids || []).filter(id => q.memory_decisions[id]));
      for (const id of q.memory_ids || []) if (!q.memory_decisions[id]) q.memory_decisions[id] = 'keep';
      deriveCategory(q);
    }
  }
  const status = byId('save-status');
  let storageAvailable = true;
  let prefix = config.invocation_prefix;

  function nonempty(value) {
    return Array.isArray(value) ? value.length > 0 : typeof value === 'string' && value.trim().length > 0;
  }

  function yamlScalar(text, indent) {
    const value = String(text);
    if (value.includes('\n')) {
      const pad = ' '.repeat(indent);
      return '|\n' + value.replace(/\s+$/, '').split('\n').map(line => pad + line).join('\n');
    }
    return /^[A-Za-z0-9][A-Za-z0-9 ._\/-]*$/.test(value) && !/^(true|false|null|yes|no|on|off)$/i.test(value) ? value : JSON.stringify(value);
  }

  function yaml(node, indent) {
    // A small emitter for the handoff: maps, lists and scalars; block scalars keep multi-line text as typed.
    const pad = ' '.repeat(indent);
    if (Array.isArray(node)) {
      if (node.every(item => typeof item === 'string' && !item.includes('\n') && /^[A-Z]\d{2}$/.test(item))) return ' [' + node.join(', ') + ']';
      return '\n' + node.map(item => pad + '- ' + (typeof item === 'object' ? yaml(item, indent + 2).replace(/^\n/, '').trimStart() : yamlScalar(item, indent + 2))).join('\n');
    }
    if (node && typeof node === 'object') {
      return '\n' + Object.entries(node).map(([key, value]) => pad + key + ':' + yaml(value, indent + 2)).join('\n');
    }
    return ' ' + yamlScalar(node, indent);
  }

  function handoff() {
    const trigger = prefix === 'slash' ? '/' : '$';
    const decisions = {};
    const checks = {};
    for (const q of state.questions) {
      if (q.kind === 'memory-category') {
        const entry = {};
        for (const key of ['keep', 'skip', 'unsure']) {
          const ids = q.memory_ids.filter(id => (q.memory_decisions || {})[id] === key);
          if (ids.length) entry[key] = ids;
        }
        const also = (q.additions || []).filter(text => text.trim());
        if (also.length) entry.also = also;
        if ((q.comment || '').trim()) entry.note = q.comment.trim();
        if (Object.keys(entry).length) decisions[q.category_id] = entry;
      } else if (q.confirmation && q.confirmation !== 'edited') {
        checks[q.id] = q.confirmation;
      } else if (nonempty(q.answer)) {
        checks[q.id] = Array.isArray(q.answer) ? q.answer : q.answer;
      }
    }
    // The team's slug names its directories; team_name is the name as the maintainer typed it, for the instance.
    const document = config.team ? {team: config.team, team_name: config.team_name || config.team} : {};
    Object.assign(document, {run: config.run_path, scratch: config.scratch_path, defaults: 'keep'});
    if (Object.keys(decisions).length) document.decisions = decisions;
    if (Object.keys(checks).length) document.checks = checks;
    if (state.participants) document.participants = state.participants;
    if (state.date) document.date = state.date;
    if (state.transcript.trim()) document.transcript = 'supplied in interview-transcript.md (download it from the page)';
    return [trigger + 'xmemory-prepare-memory',
      '# Every proposal started as Keep; the keep lists include the ones left untouched. Checks not listed are pending.',
      yaml(document, 0).replace(/^\n/, ''),
      '# Reconcile these into the run, then check readiness before designing.'].join('\n');
  }

  function deriveCategory(q) {
    const values = q.memory_ids.map(id => (q.memory_decisions || {})[id] || 'pending');
    const decision = values.includes('keep') ? 'agree' : values.every(v => v === 'skip') ? 'disagree' : values.every(v => v === 'pending') ? 'pending' : 'defer';
    q.memory_decision = decision;
    q.answer = {agree: 'Agree', disagree: 'Disagree', defer: 'Not sure', pending: null}[decision];
    q.status = decision === 'pending' ? 'pending' : decision === 'defer' ? 'follow-up' : 'answered';
  }

  function downloadAnswers() {
    download('interview-results.json', JSON.stringify({...state, source_run: config.run_path}, null, 2) + '\n', 'application/json');
  }

  function refresh() {
    const completed = state.questions.filter(q => q.status === 'answered' && nonempty(q.answer)).length;
    const required = state.questions.filter(q => q.required);
    const pending = required.filter(q => q.status !== 'answered' || !nonempty(q.answer)).length;
    const categories = state.questions.filter(q => q.kind === 'memory-category');
    const allItems = categories.flatMap(q => q.memory_ids);
    const keptItems = categories.flatMap(q => q.memory_ids.filter(id => (q.memory_decisions || {})[id] === 'keep')).length;
    const touchedItems = categories.flatMap(q => q.memory_ids.filter(id => isTouched(q, id))).length;
    byId('interview-progress').textContent = allItems.length ? keptItems + ' of ' + allItems.length + ' proposals kept across ' + categories.length + ' kinds; ' + (touchedItems ? touchedItems + ' changed or confirmed by you.' : 'all by default so far. Skip what should not be remembered.') : completed + ' answered.';
    byId('next-command').value = handoff();
    byId('transcript-state').textContent = state.transcript.trim() ? 'Transcript supplied; retained verbatim.' : 'No transcript supplied yet.';
    dataNode.textContent = JSON.stringify({...config, invocation_prefix: prefix, interview: state}).replace(/</g, '\\u003c');
  }

  function save() {
    state.updated_at = new Date().toISOString();
    try {
      localStorage.setItem(storageKey, JSON.stringify({interview: state, invocation_prefix: prefix}));
      status.textContent = 'Saved in this browser.';
    } catch {
      storageAvailable = false;
      status.textContent = 'Browser storage unavailable. Download results or copy the handoff before closing.';
    }
    refresh();
    // The live session bridge, when present, keeps the session's JSON in step with this page.
    window.dispatchEvent(new CustomEvent('interview-saved', {detail: {interview: state, touched, invocation_prefix: prefix, handoff: byId('next-command').value}}));
  }

  function element(tag, text, className) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function editor(initial, onSave, onCancel) {
    const box = element('div', undefined, 'editor');
    const area = element('textarea'); area.rows = 3; area.value = initial || '';
    const row = element('div', undefined, 'actions');
    const saveButton = element('button', 'Save'); saveButton.type = 'button';
    const cancelButton = element('button', 'Cancel'); cancelButton.type = 'button'; cancelButton.className = 'secondary';
    saveButton.addEventListener('click', () => { if (area.value.trim()) onSave(area.value.trim()); else onCancel(); });
    cancelButton.addEventListener('click', onCancel);
    row.append(saveButton, cancelButton);
    box.append(area, row);
    return box;
  }

  function contributionList(container, items, onChange) {
    // Saved free text shown as the maintainer's own entries, each editable or removable.
    container.replaceChildren();
    items.forEach((text, k) => {
      const li = element('li', undefined, 'contribution');
      const show = () => {
        li.replaceChildren(element('span', 'Added · ', 'meta'), element('span', text));
        const row = element('div', undefined, 'actions quick-check item-actions');
        const edit = element('button', 'Edit'); edit.type = 'button';
        const remove = element('button', 'Delete'); remove.type = 'button';
        edit.addEventListener('click', () => { li.replaceChildren(editor(text, value => { items[k] = value; onChange(); }, show)); });
        remove.addEventListener('click', () => { items.splice(k, 1); onChange(); });
        row.append(edit, remove); li.append(row);
      };
      show();
      container.append(li);
    });
  }

  function mountQuestions() {
    const container = byId('question-controls');
    const factChecks = byId('fact-check-controls');
    container.replaceChildren();
    factChecks.replaceChildren();
    for (const [index, q] of state.questions.entries()) {
      const card = element('article', undefined, 'question-card');
      card.id = q.id;
      const category = q.kind === 'memory-category';
      card.append(element('h3', category ? q.proposal : q.belief || q.prompt));
      const itemButtons = [];
      let refreshAdditions = () => {};
      if (category) {
        card.append(element('p', q.scope, 'meta'));
        const preview = element('div', undefined, 'memory-preview');
        preview.append(element('strong', 'What we propose to remember'));
        const items = q.memory_preview || [];
        q.memory_decisions = q.memory_decisions || {};
        if (items.length) {
          const list = element('ul', undefined, 'memory-items');
          items.forEach((statement, k) => {
            const id = (q.memory_ids || [])[k] || ('item' + k);
            const li = element('li');
            li.id = id;
            li.append(element('span', id + ' · ', 'meta'), element('span', statement));
            const row = element('div', undefined, 'actions quick-check item-actions');
            for (const [text, value] of [['Keep', 'keep'], ['Skip', 'skip'], ['Not sure', 'unsure']]) {
              const b = element('button', text); b.type = 'button';
              b.setAttribute('aria-pressed', String(q.memory_decisions[id] === value));
              b.classList.toggle('defaulted', !isTouched(q, id));
              b.addEventListener('click', () => {
                q.memory_decisions[id] = value;
                touch(q, [id]);
                for (const peer of row.children) { peer.setAttribute('aria-pressed', String(peer === b)); peer.classList.remove('defaulted'); }
                deriveCategory(q); syncCategoryButtons(); save();
              });
              row.append(b);
            }
            itemButtons.push([id, row]);
            li.append(row); list.append(li);
          });
          preview.append(list);
        } else preview.append(element('p', 'No concrete proposals were written for this kind yet.'));
        q.additions = Array.isArray(q.additions) ? q.additions : (q.additions ? [q.additions] : []);
        const added = element('ul', undefined, 'memory-items contributions');
        preview.append(added);
        card.append(preview);
        refreshAdditions = () => { contributionList(added, q.additions, () => { refreshAdditions(); save(); }); };
        refreshAdditions();
      }
      const feedback = element('p', '', 'meta');
      const actions = element('div', undefined, 'actions quick-check');
      const syncCategoryButtons = () => {
        for (const peer of actions.children) peer.setAttribute('aria-pressed', String(peer.dataset.value === q.memory_decision));
      };
      const detail = element('details');
      detail.append(element('summary', category ? 'Missing or wrong here?' : 'Answer in your own words'));
      if (!category) detail.append(element('p', q.prompt));
      if (category) {
        detail.append(editor('', value => { q.additions.push(value); refreshAdditions(); detail.open = false; save(); }, () => { detail.open = false; }));
      }
      const label = element('label', 'Answer or correction');
      label.htmlFor = 'answer-' + index;
      let control;
      if (q.control === 'select' || q.control === 'multiselect') {
        control = element('select');
        control.multiple = q.control === 'multiselect';
        if (!control.multiple) {
          const empty = element('option', 'Choose…'); empty.value = ''; control.append(empty);
        }
        for (const choice of q.options) {
          const option = element('option', choice); option.value = choice;
          option.selected = Array.isArray(q.answer) ? q.answer.includes(choice) : q.answer === choice;
          control.append(option);
        }
      } else {
        control = element('textarea'); control.rows = 2;
        control.value = q.answer || '';
      }
      control.id = label.htmlFor;
      if (!category && q.control === 'textarea') {
        // A free-text answer is saved explicitly and then shown as the maintainer's own entry.
        const answered = element('ul', undefined, 'memory-items contributions');
        const items = typeof q.answer === 'string' && q.answer && q.confirmation === 'edited' ? [q.answer] : [];
        const refreshAnswer = () => {
          q.answer = items[0] || null;
          q.status = items[0] ? 'answered' : 'pending';
          if (items[0]) q.confirmation = 'edited'; else delete q.confirmation;
          delete q.confirmed_belief;
          contributionList(answered, items, () => { refreshAnswer(); save(); });
        };
        contributionList(answered, items, () => { refreshAnswer(); save(); });
        card.append(answered);
        detail.append(editor('', value => { items.splice(0, items.length, value); refreshAnswer(); detail.open = false; save(); }, () => { detail.open = false; }));
      } else if (!category) {
        control.addEventListener('input', () => {
          q.answer = control.multiple ? Array.from(control.selectedOptions, option => option.value) : control.value;
          q.status = nonempty(q.answer) ? 'answered' : 'pending';
          q.confirmation = 'edited'; delete q.confirmed_belief; save();
        });
        detail.append(label, control);
      }
      if (category) {
        for (const [text, value, item] of [['Keep all', 'agree', 'keep'], ['Skip all', 'disagree', 'skip'], ['Not sure', 'defer', 'unsure']]) {
          const button = element('button', text); button.type = 'button'; button.dataset.value = value;
          button.setAttribute('aria-pressed', String(q.memory_decision === value));
          button.addEventListener('click', () => {
            for (const id of q.memory_ids) q.memory_decisions[id] = item;
            touch(q, q.memory_ids);
            for (const [id, row] of itemButtons) for (const peer of row.children) { peer.setAttribute('aria-pressed', String(peer.textContent === {keep: 'Keep', skip: 'Skip', unsure: 'Not sure'}[item])); peer.classList.remove('defaulted'); }
            deriveCategory(q); syncCategoryButtons(); save();
          });
          actions.append(button);
        }
      } else if (q.belief) {
        for (const [text, value] of [['Looks right', 'confirmed'], ['Not quite', 'disputed'], ['Not sure', 'uncertain']]) {
          const button = element('button', text); button.type = 'button';
          button.setAttribute('aria-pressed', String(q.confirmation === value));
          button.addEventListener('click', () => {
            q.confirmation = value;
            q.status = value === 'confirmed' ? 'answered' : 'follow-up';
            // Confirmation is explicit feedback on this belief, never an inferred answer to the full question.
            q.confirmed_belief = value === 'confirmed' ? q.belief : '';
            if (q.control === 'textarea') {
              q.answer = value === 'confirmed' ? 'Confirmed observation: ' + q.belief : null;
            }
            if (q.control !== 'textarea' && !nonempty(q.answer)) q.status = 'follow-up';
            for (const peer of actions.children) peer.setAttribute('aria-pressed', String(peer === button));
            if (value === 'disputed') detail.open = true;
            save();
          });
          actions.append(button);
        }
      } else if (q.control === 'select') {
        for (const choice of q.options) {
          const button = element('button', choice); button.type = 'button';
          button.addEventListener('click', () => { control.value = choice; control.dispatchEvent(new Event('input')); });
          actions.append(button);
        }
      } else {
        const skip = element('button', 'Leave open'); skip.type = 'button';
        skip.addEventListener('click', () => { q.status = 'follow-up'; save(); });
        actions.append(skip);
      }
      card.append(actions, feedback);
      const evidence = element('details');
      evidence.append(element('summary', 'Where this comes from'));
      const why = [category ? q.belief : '', q.context].filter(Boolean).join(' ');
      if (why) evidence.append(element('p', why));
      const sources = config.evidence || {};
      const known = q.evidence_ids.filter(id => sources[id]);
      if (known.length) {
        const list = element('ul', undefined, 'evidence-links');
        for (const id of known) {
          const item = element('li');
          const source = sources[id];
          if (source.url) {
            const link = element('a', source.label || id); link.href = source.url; item.append(link);
          } else item.append(element('span', source.label || id));
          if (source.summary) item.append(document.createTextNode(' · ' + source.summary));
          list.append(item);
        }
        evidence.append(list);
      } else if (q.evidence_ids.length) evidence.append(element('p', q.evidence_ids.join(', '), 'meta'));
      else if (!why) evidence.append(element('p', 'See the source documents below.'));
      card.append(detail, evidence);
      (category ? container : factChecks).append(card);
    }
    byId('fact-checks').hidden = factChecks.childElementCount === 0;
  }

  function download(name, content, type) {
    const url = URL.createObjectURL(new Blob([content], {type}));
    const link = element('a');
    link.href = url;
    link.download = name;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  try {
    const stored = JSON.parse(localStorage.getItem(storageKey) || 'null');
    const incomingDate = Date.parse(state.updated_at || '') || 0;
    const storedDate = Date.parse(stored?.interview?.updated_at || '') || 0;
    // Reuse answers only for the same question definitions; never erase a regenerated source answer.
    if (storedDate > incomingDate && JSON.stringify(stored.interview.questions.map(q => [q.id, q.prompt, q.belief, q.control, q.options, q.kind, q.category_id, q.proposal, q.scope, q.context, q.evidence_ids, q.memory_preview, q.memory_ids])) ===
        JSON.stringify(state.questions.map(q => [q.id, q.prompt, q.belief, q.control, q.options, q.kind, q.category_id, q.proposal, q.scope, q.context, q.evidence_ids, q.memory_preview, q.memory_ids]))) {
      state = stored.interview;
      prefix = stored.invocation_prefix === 'slash' ? 'slash' : 'dollar';
    }
  } catch { storageAvailable = false; }

  applyDefaults();
  mountQuestions();
  function revealHash() {
    const id = decodeURIComponent(location.hash.slice(1));
    const target = id && document.getElementById(id);
    if (!target || !target.matches('.question-card, .memory-items li')) return;
    for (let node = target.parentElement; node; node = node.parentElement) if (node.tagName === 'DETAILS') node.open = true;
    for (const old of document.querySelectorAll('.linked')) old.classList.remove('linked');
    target.classList.add('linked');
    target.scrollIntoView({block: 'center'});
  }
  window.addEventListener('hashchange', revealHash);
  revealHash();
  for (const key of ['participants', 'date', 'transcript']) {
    byId(key).value = state[key];
    byId(key).addEventListener('input', () => { state[key] = byId(key).value; save(); });
  }
  for (const radio of document.querySelectorAll('input[name="invocation-prefix"]')) {
    radio.checked = radio.value === prefix;
    radio.addEventListener('change', () => { prefix = radio.value; save(); });
  }
  byId('download-results').addEventListener('click', downloadAnswers);
  byId('download-transcript').addEventListener('click', () => download('interview-transcript.md', state.transcript, 'text/markdown'));
  byId('download-report').addEventListener('click', () => {
    refresh();
    // The copy starts from embedded state, even when storage is disabled or it is moved elsewhere.
    download('report-with-answers.html', '<!doctype html>\n' + document.documentElement.outerHTML, 'text/html');
  });
  byId('copy-command').addEventListener('click', async () => {
    const command = byId('next-command');
    try {
      await navigator.clipboard.writeText(command.value);
      byId('copy-status').textContent = 'Copied.';
    } catch {
      byId('copy-status').textContent = 'The browser refused clipboard access; copy the command from the box below.';
    }
  });
  status.textContent = storageAvailable ? 'Choices are saved in this browser until you download them.' :
    'Browser storage unavailable. Download results or copy the handoff before closing.';
  refresh();
})();
