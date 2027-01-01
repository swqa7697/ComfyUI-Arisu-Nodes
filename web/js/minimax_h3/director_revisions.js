// Batch selections are local to this editor. A job receives only an ordered snapshot.
import { keepScrollWheel } from '../common/canvas_gestures.js';
import { el } from '../common/dom.js';
import { secondsLabel, timeline } from './director_document.js';
import { segmentThumbnail } from './director_media.js';

export function revisionForm(ui, doc, submit, disabled, writingControls) {
  const { state } = ui;
  state.batch ??= {
    scope: 'all',
    selected: new Set([doc.selected]),
    mode: 'direction',
    check: true,
    append: false,
    request: '',
  };
  const settings = state.batch;
  const targets = () =>
    doc.segments.filter((s) =>
      settings.scope === 'all' ? true : settings.scope === 'current' ? s.id === doc.selected : settings.selected.has(s.id),
    );
  const request = ui.field(
    'Revision request',
    settings.request,
    (value) => {
      settings.request = value;
    },
    { multiline: true },
  );
  const input = request.querySelector('textarea');
  input.rows = 6;
  input.placeholder = 'Describe the changes and any details to preserve across the selected segments.';
  const status = el('p', { className: 'meta', role: 'status' });
  const start = ui.button('', () => {
    const error = Array.from(input.value).length > 16384 ? 'Keep the revision request within 16,384 characters.' : '';
    input.setCustomValidity(input.value.trim() ? error : 'Enter a revision request.');
    if (!input.reportValidity()) return;
    const segments = targets();
    if (!segments.length) return;
    return submit(
      {
        task: 'revise',
        targets: segments.map((s) => s.id),
        request: settings.request,
        mode: settings.mode,
        check: settings.check,
      },
      settings.append && segments.length === doc.segments.length,
    );
  });
  start.className = 'primary';
  const scope = ui.select(
    'Scope',
    settings.scope,
    [
      ['all', 'Entire film'],
      ['selected', 'Selected segments'],
      ['current', 'Current segment'],
    ],
    (value) => {
      settings.scope = value;
      refresh();
    },
  );
  const mode = ui.select(
    'Revision mode',
    settings.mode,
    [
      ['direction', 'Prompts and direction'],
      ['prompts', 'Prompts only'],
    ],
    (value) => {
      settings.mode = value;
      refresh();
    },
  );
  const check = ui.check('Check continuity after revision', settings.check, (value) => {
    settings.check = value;
    refresh();
  });
  const append = ui.check('Append request to Film Requirements', settings.append, (value) => {
    settings.append = value;
  });
  const summary = el('p', { className: 'meta' });
  const info = el('p', { className: 'meta' });
  const audio = el('div');
  const list = el('div', { className: 'revision-list', onwheel: keepScrollWheel });
  const rows = [];
  let anchor;
  function setSelected(index, checked) {
    const id = doc.segments[index].id;
    if (checked) settings.selected.add(id);
    else settings.selected.delete(id);
    rows[index].checked = checked;
  }
  function selectEach(predicate) {
    for (const [i, row] of rows.entries()) setSelected(i, predicate(row));
    anchor = undefined;
    refresh();
  }
  const custom = el('section', { className: 'revision-choice' }, [
    el('div', { className: 'actions' }, [
      ui.button('Select all', () => selectEach(() => true)),
      ui.button('Deselect all', () => selectEach(() => false)),
      ui.button('Invert', () => selectEach((row) => !row.checked)),
      el('small', { textContent: 'Shift-click to select a range.' }),
    ]),
    list,
  ]);
  function fillList() {
    const times = timeline(doc);
    for (const [i, segment] of doc.segments.entries()) {
      const box = el('input', { type: 'checkbox', checked: settings.selected.has(segment.id), ariaLabel: `Segment ${i + 1}` });
      box.onclick = (event) => {
        const from = event.shiftKey && anchor != null ? anchor : i;
        for (let j = Math.min(i, from); j <= Math.max(i, from); j++) setSelected(j, box.checked);
        anchor = i;
        refresh();
      };
      rows.push(box);
      const name = segment.intent || segment.prompt || 'Untitled segment';
      const thumb = segmentThumbnail(doc, segment);
      list.append(
        el('label', { title: name }, [
          box,
          el('span', { textContent: String(i + 1).padStart(2, '0') }),
          ...(thumb ? [thumb] : []),
          el('strong', { textContent: name }),
          el('small', { textContent: secondsLabel(times[i].end - times[i].start) }),
        ]),
      );
    }
  }
  function refresh() {
    const segments = targets();
    const n = segments.length;
    const full = n === doc.segments.length;
    custom.hidden = settings.scope !== 'selected';
    if (!custom.hidden && !rows.length) fillList();
    append.hidden = !full;
    summary.textContent =
      settings.scope === 'current'
        ? `Segment ${doc.segments.indexOf(segments[0]) + 1} · ${segments[0]?.intent || 'Untitled segment'}`
        : `${n} of ${doc.segments.length} segments · The director reads the full film.`;
    info.textContent =
      settings.mode === 'prompts'
        ? 'Keep segment direction, outline, continuity and coverage unchanged.'
        : `Update intent, opening and closing.${full ? ' Also update the outline, continuity and coverage.' : ''}`;
    const missing = segments.find((s) => !s.skill);
    start.disabled = disabled || !n || !!missing;
    start.textContent = `Revise ${n} segment${n === 1 ? '' : 's'}`;
    if (!n) status.textContent = 'Select at least one segment.';
    else if (missing) status.textContent = `Choose a writing skill for segment ${doc.segments.indexOf(missing) + 1} before revising.`;
    else
      status.textContent = `1 director + ${n} writer${n === 1 ? '' : 's'}${settings.check ? ' + review' : ''} · At least ${1 + n + Number(settings.check)} steps`;
    audio.replaceChildren(...writingControls(segments));
    audio.hidden = !audio.childElementCount;
  }
  refresh();
  return {
    fields: [
      el('div', { className: 'columns' }, [
        el('div', { className: 'stack' }, [scope, summary, custom, request]),
        el('div', { className: 'stack' }, [
          mode,
          info,
          el('p', { className: 'meta', textContent: 'Keep the same segment order, timing, transitions, assets and writing skills.' }),
          check,
          append,
          audio,
        ]),
      ]),
    ],
    status,
    start,
  };
}
