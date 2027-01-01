// Present the validated Director result alongside the current film, including changes made while preparing it.
import { el } from '../common/dom.js';
import { openAgentActivity } from './agent_activity.js';
import { bindingKind, orderedTags, secondsLabel, timeline, timing } from './director_document.js';
import { generationTime } from './workbench_sessions.js';

// Keep each agent result bounded and separate from the combined, local proposal.
export function recordDirectorDraft(run, job) {
  const submitted = run.directorSubmission;
  if (new TextEncoder().encode(job.draft).length > 256 * 1024) throw new Error('Director draft exceeds 256 KiB.');
  const draft = JSON.parse(job.draft);
  const { prior, targets } = submitted;
  if (
    targets &&
    (draft.version !== 1 || draft.changes?.length !== targets.length || !draft.changes.every((segment, i) => segment.id === targets[i]))
  )
    throw new Error('The revision does not match the selected segments.');
  if (prior) {
    const changes = new Map((prior.changes ?? [prior.segment]).map((segment) => [segment.id, segment]));
    for (const next of draft.changes) changes.set(next.id, next);
    draft.changes = submitted.before.segments.filter((segment) => changes.has(segment.id)).map((segment) => changes.get(segment.id));
    draft.film_changes ??= prior.film_changes;
    submitted.context = `${targets.length} revised this round · ${draft.changes.length} in the combined draft · ${submitted.mode === 'direction' ? 'Prompts and direction' : 'Prompts only'}`;
    submitted.previousReview = {
      checks: prior.review?.checks ?? [],
      conflicts: prior.plan?.conflicts ?? [],
      pending: [...(prior.suggestions ?? []), ...(prior.review?.corrections ?? [])].filter(
        (item) => !submitted.instructions.includes(item),
      ),
    };
    delete submitted.prior;
  }
  submitted.boundAssets = new Set(
    (draft.segments ?? draft.changes ?? [draft.segment]).flatMap((segment) => segment.bindings.map((binding) => binding.asset_id)),
  );
  submitted.draft = draft;
  submitted.choices = new Map();
  if (typeof job.director_tail_frames !== 'boolean' || !draft.segment) return;
  submitted.context = job.director_tail_frames
    ? `Used tail frames from segment ${submitted.previousSegment}.`
    : submitted.previousSegment
      ? 'Used the film plan. Previous tail frames were unavailable.'
      : 'Used the film plan.';
}

// The selected render card and unrelated library edits do not change the creative context.
function revisionSource(doc) {
  const assets = new Map(doc.assets.map((asset) => [asset.id, asset]));
  const bound = new Set(doc.segments.flatMap((segment) => segment.bindings.map((binding) => binding.asset_id)));
  return JSON.stringify([
    doc.uid,
    doc.film,
    doc.outline,
    doc.continuity,
    doc.coverage,
    doc.segments,
    [...bound].map((id) => assets.get(id)),
  ]);
}

function mergedRevision(doc, draft, submission) {
  const changes = new Map((draft.changes ?? [draft.segment]).map((segment) => [segment.id, segment]));
  const segments = doc.segments.map((segment) => {
    const next = changes.get(segment.id);
    if (!next) return segment;
    changes.delete(segment.id);
    return { ...next, uid: segment.uid ?? next.uid };
  });
  if (changes.size) throw new Error('A segment was removed. Restore the sequence or revise again.');
  const film = submission.newBrief ? { ...doc.film, brief: submission.newBrief } : doc.film;
  return { ...doc, ...draft.film_changes, film, segments };
}

// Require the submitted film or the already applied proposal. Undo can restore either.
export function checkRevisionSource(doc, draft, submission) {
  const current = revisionSource(doc);
  if (current !== revisionSource(submission.before) && current !== revisionSource(mergedRevision(submission.before, draft, submission)))
    throw new Error('The film or a bound asset changed. Undo the edit or generate a new revision.');
}

export function applyDraft(doc, draft, submission) {
  const index = draft.segment ? doc.segments.findIndex((item) => item.id === draft.segment.id) : -1;
  if (draft.segment && (index < 0 || (submission?.uid && doc.segments[index].uid !== submission.uid)))
    throw new Error('This segment was removed. Undo its removal or generate a new draft.');
  const assets = new Map(doc.assets.map((asset) => [asset.id, asset]));
  for (const segment of draft.segments ?? draft.changes ?? [draft.segment]) {
    for (const { asset_id, role } of segment.bindings) {
      const asset = assets.get(asset_id);
      const submitted = submission?.assets?.get(asset_id);
      const needed = `Segment ${segment.id} needs ${submitted?.path ?? asset?.path ?? asset_id}.`;
      if (!asset) throw new Error(`${needed} Reselect the missing asset in Asset Library or undo its removal.`);
      if (asset.muted) throw new Error(`${needed} Unmute the asset in Asset Library to apply this draft.`);
      if (asset.kind !== bindingKind(role))
        throw new Error(
          `${needed} The ${role} role requires a file of type ${bindingKind(role)}. Restore the source or generate a new draft.`,
        );
      if (submitted && (asset.root !== submitted.root || asset.path !== submitted.path))
        throw new Error(`${needed} Its source has changed. Restore the submitted source or generate a new draft.`);
    }
    if (!segment.prompt.includes('<')) continue;
    const tags = orderedTags(doc, segment, assets);
    for (const [tag, kind, id] of segment.prompt.matchAll(/<(Picture|Video|Audio):([^<>\s]+)>/g)) {
      if (!tags[kind].some((binding) => binding.asset_id === id))
        throw new Error(`Segment ${segment.id} uses ${tag}. Restore its soundtrack or keyframe tag setting, or generate a new draft.`);
    }
  }
  if (draft.changes || draft.segment) {
    if (draft.changes) checkRevisionSource(doc, draft, submission);
    const next = mergedRevision(doc, draft, submission);
    if (new TextEncoder().encode(JSON.stringify(next)).length > 1024 * 1024)
      throw new Error('The updated film exceeds 1 MiB. Shorten the revision and try again.');
    Object.assign(doc, next);
  } else {
    const existing = new Map(doc.segments.map((segment) => [segment.id, segment.uid]));
    doc.segments = draft.segments.map((segment) => ({ ...segment, uid: existing.get(segment.id) ?? segment.uid }));
    for (const field of ['outline', 'continuity', 'coverage']) doc[field] = draft[field];
    if (!doc.segments.some((item) => item.id === doc.selected)) doc.selected = doc.segments[0].id;
  }
}

const grid = (...items) => el('div', { className: 'review-grid' }, items);
const section = (label, text) => el('section', {}, [el('strong', { textContent: label }), el('p', { textContent: text })]);

function advice(doc, item) {
  if (typeof item === 'string') return el('p', { textContent: item });
  const position = doc.segments.findIndex((segment) => segment.id === item.segment_id) + 1;
  const body = [item.reason, item.instruction, ...(item.preserve.length ? [`Preserve · ${item.preserve.join(', ')}`] : [])];
  return section(`Segment ${position} · ${item.priority} · ${item.category}`, body.join('\n'));
}

function proposalSections(data, submission) {
  const doc = submission.before;
  const plan = data.plan;
  const review = data.review;
  const position = (id) => doc.segments.findIndex((s) => s.id === id) + 1;
  const positions = (ids) => ids.map(position).join(', ');
  const checkRow = (item) =>
    section([item.status.toUpperCase(), item.requirement, positions(item.segment_ids)].filter(Boolean).join(' · '), item.detail);
  const planItems = [
    grid(section('Shared rules', plan.global_rules), section('Preserve', plan.preserve), section('Boundaries', plan.boundaries)),
    section('Continuity', plan.continuity),
    ...(submission.instructions ?? []).map((item) => advice(doc, item)),
    ...plan.coverage.map((item) => section(item.requirement, `Segments ${positions(item.segment_ids)}`)),
    ...plan.segments.map((row) => section(`Segment ${position(row.id)}`, row.instruction)),
  ];
  const blocks = [el('details', { className: 'revision-notes' }, [el('summary', { textContent: 'Revision plan' }), ...planItems])];
  if (data.film_changes) {
    const coverage = (doc) =>
      Object.entries(doc.coverage)
        .map(([requirement, ids]) => `${requirement} · ${positions(ids)}`)
        .join('\n');
    blocks.push(
      el('details', { className: 'revision-notes' }, [
        el('summary', { textContent: 'Film changes' }),
        ...['outline', 'continuity', 'coverage'].map((key) => {
          const content = (doc) => (key === 'coverage' ? coverage(doc) : doc[key]);
          return grid(section(`Submitted ${key}`, content(submission.before)), section(`Proposed ${key}`, content(data.film_changes)));
        }),
      ]),
    );
  }
  if (submission.newBrief)
    blocks.push(
      el('details', { className: 'revision-notes' }, [
        el('summary', { textContent: 'Append request to Film Requirements' }),
        section('Proposed Film Requirements', submission.newBrief),
      ]),
    );
  if (plan.conflicts.length) blocks.push(section('Conflicts', plan.conflicts.join('\n')));
  if (review) {
    const issues = review.checks.filter((item) => item.status !== 'pass');
    blocks.push(
      el('details', { className: 'revision-notes', open: !!issues.length }, [
        el('summary', { textContent: `Continuity review · ${review.checks.length - issues.length} of ${review.checks.length} passed` }),
        ...review.checks.map(checkRow),
      ]),
    );
  } else blocks.push(section('Continuity review', 'Skipped for this revision.'));
  const earlier = submission.previousReview;
  if (earlier && (earlier.checks.length || earlier.pending.length || earlier.conflicts.length))
    blocks.push(
      el('details', { className: 'revision-notes' }, [
        el('summary', { textContent: 'Previous draft review · Read only' }),
        ...earlier.checks.map(checkRow),
        ...earlier.conflicts.map((reason) => section('Previous conflict', reason)),
        ...earlier.pending.map((item) => advice(doc, item)),
      ]),
    );
  return blocks;
}

function suggestionList(submission, items, correct, disabled, follow) {
  const { before: doc, choices } = submission;
  const title = correct ? 'Suggested corrections' : 'Suggested revisions';
  const panel = el('section', { className: 'suggestions' }, [el('h3', { textContent: title })]);
  const submit = el('button', { onclick: () => follow(selected(), correct) });
  const entries = [];
  const selected = () => entries.filter((entry) => entry.box.checked).map((entry) => entry.item);
  function update() {
    for (const { box, item } of entries) choices.set(item, box.checked);
    const count = new Set(selected().map((item) => item.segment_id)).size;
    submit.textContent = `${correct ? 'Fix selected' : 'Revise selected'} (${count})`;
    submit.disabled = disabled || !count;
  }
  for (const item of items) {
    if (typeof item === 'string') {
      panel.append(el('p', { textContent: item }));
      continue;
    }
    const position = doc.segments.findIndex((segment) => segment.id === item.segment_id) + 1;
    const box = el('input', {
      type: 'checkbox',
      ariaLabel: `${correct ? 'Correction' : 'Suggestion'} ${entries.length + 1} for segment ${position}`,
      ariaDescription: item.instruction,
      checked: choices.get(item) ?? item.priority !== 'optional',
      onchange: update,
    });
    entries.push({ box, item });
    panel.append(el('label', {}, [box, advice(doc, item)]));
  }
  function toggle(checked) {
    for (const row of entries) row.box.checked = checked;
    update();
  }
  if (entries.length) {
    panel.append(
      el('div', { className: 'suggestion-actions' }, [
        el('button', { textContent: 'Select all', onclick: () => toggle(true) }),
        el('button', { textContent: 'Deselect all', onclick: () => toggle(false) }),
        submit,
      ]),
    );
    update();
  }
  return panel;
}

export function openDirectorReview(run, read, apply, follow) {
  if (run.activity) return;
  const element = el('div', { className: 'arisu-film-review' });
  // Shared activity dialog owns focus, Escape, the streamed logs, and the Apply button.
  const style = el('style', {
    textContent: `
    .arisu-film-review{overflow:auto;flex:1;padding:2px;scrollbar-width:thin;min-height:0}
    .arisu-film-review{--edge:var(--border-color,#555)}
    .arisu-film-review section{min-width:0}
    .arisu-film-review .review-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(190px,100%),1fr));gap:12px 18px}
    .arisu-film-review>.review-grid,.arisu-film-review>section{margin-bottom:16px}
    .arisu-film-review details{border:1px solid var(--edge);border-radius:6px;margin-bottom:6px}
    .arisu-film-review p{white-space:pre-wrap;margin:4px 0 0;overflow-wrap:anywhere;line-height:1.55}
    .arisu-film-review summary{cursor:pointer;font-weight:600;padding:10px 12px;overflow-wrap:anywhere}
    .arisu-film-review details[open]>summary{background:color-mix(in srgb,var(--arisu-blue,#adbfd2) 12%,transparent)}
    .arisu-film-review details>p{padding:0 12px 10px}
    .arisu-film-review .review-grid.prompts,.arisu-film-review .shot-info{padding:12px}
    .arisu-film-review .shot-info{border-top:1px solid var(--edge);background:var(--comfy-input-bg,#222)}
    .arisu-film-review .shot-info section:last-child{grid-column:1/-1}
    .arisu-film-review .prompts section{padding:8px 10px;border-inline-start:2px solid var(--edge);background:var(--comfy-input-bg,#222)}
    .arisu-film-review .prompts section:last-child{border-inline-start-color:var(--arisu-blue)}
    .arisu-film-review .revision-notes>:not(summary){display:grid;padding:8px 12px}
    .arisu-film-review .suggestions{margin-block:14px}
    .arisu-film-review .suggestions label{display:flex;align-items:start;gap:8px;border-top:1px solid var(--edge);padding:10px 0;cursor:pointer}
    .arisu-film-review .suggestions input{margin-top:4px;flex:none;accent-color:var(--arisu-blue)}
    .arisu-film-review .suggestion-actions{display:flex;flex-wrap:wrap;gap:8px}
    .arisu-film-review .suggestion-actions button:last-child{margin-inline-start:auto;color:var(--arisu-blue)}
    .arisu-film-review h3{font-size:14px;margin:0 0 8px}
    .arisu-film-review strong{color:color-mix(in srgb,var(--input-text,#ddd) 82%,var(--comfy-menu-bg,#222));overflow-wrap:anywhere}
    .arisu-film-review .prompts section:last-child strong{color:var(--arisu-blue,#b5cbdf)}

  `,
  });
  let last = '';
  const snapshot = () => {
    const doc = read();
    let applied = false;
    let applyError = '';
    if (run.draft) {
      const copy = structuredClone(doc);
      try {
        applyDraft(copy, run.directorSubmission.draft, run.directorSubmission);
        applied = JSON.stringify(copy) === JSON.stringify(doc);
      } catch (error) {
        applyError = error.message;
      }
    }
    return {
      job: run.activityJob,
      authorization: run.authorization,
      running: run.running,
      message: run.status,
      generationTime: generationTime(run),
      draft: run.draft,
      hasOutput: run.hasOutput,
      applied,
      applyError,
    };
  };
  run.activity = openAgentActivity(
    snapshot,
    () => {
      run.activity = null;
    },
    undefined,
    apply,
    {
      label: 'Review Draft',
      hint: 'Apply saves the reviewed changes as one undoable edit.',
      element,
      refresh(state) {
        const doc = read();
        const signature = JSON.stringify([state.draft, doc]);
        if (signature === last) return;
        last = signature;
        if (!state.draft) {
          element.replaceChildren(style, el('p', { textContent: state.running ? 'Waiting for the director…' : 'No draft yet.' }));
          return;
        }
        const submitted = run.directorSubmission;
        const data = submitted.draft;
        const segments = data.segments ?? data.changes ?? [data.segment];
        const children = run.usage ? [section('Generation usage', run.usage)] : [];
        if (data.segments) {
          const times = timeline({ ...doc, segments });
          const runtime = secondsLabel(times.at(-1)?.end ?? 0);
          children.push(
            grid(
              section('Film Outline', data.outline),
              section('Continuity', data.continuity),
              section('Estimated Runtime', doc.film.target_runtime ? `${runtime} · Target ${doc.film.target_runtime}` : runtime),
            ),
          );
          if (run.directorSubmission?.brief)
            children.push(
              el('details', {}, [
                el('summary', { textContent: 'Submitted Film Requirements' }),
                el('p', { textContent: run.directorSubmission.brief }),
              ]),
            );
          const coverage = Object.entries(data.coverage).map(([req, ids]) =>
            section(req, ids.length ? ids.map((id) => `Segment ${segments.findIndex((s) => s.id === id) + 1}`).join(', ') : 'Uncovered'),
          );
          if (coverage.length) children.push(el('section', {}, [el('h3', { textContent: 'Story Coverage' }), grid(...coverage)]));
        } else if (run.directorSubmission?.request) {
          children.push(
            grid(section('Revision Request', run.directorSubmission.request), section('Revision Context', run.directorSubmission.context)),
          );
        }
        if (data.changes) children.push(...proposalSections(data, submitted));
        for (const segment of segments) {
          const old = doc.segments.find((item) => item.id === segment.id);
          const position = (data.segments ?? doc.segments).findIndex((item) => item.id === segment.id);
          const prefix = position >= 0 ? `${position + 1}. ` : '';
          const duration = secondsLabel(timing(doc.film, segment.seconds) ?? 0);
          children.push(
            el('details', { open: segments.length === 1 }, [
              el('summary', { textContent: `${prefix}${segment.intent} · ${duration} generated` }),
              el('div', { className: 'review-grid prompts' }, [
                ...(old ? [section('Current Prompt', old.prompt)] : []),
                section('Proposed Prompt', segment.prompt),
              ]),
              ...['intent', 'opening', 'closing']
                .filter((key) => old && old[key] !== segment[key])
                .map((key) =>
                  el('div', { className: 'review-grid prompts' }, [
                    section(`Current ${key}`, old[key]),
                    section(`Proposed ${key}`, segment[key]),
                  ]),
                ),
              el('div', { className: 'review-grid shot-info' }, [
                section(
                  'Transition',
                  segment.transition === 'cut' ? 'Hard cut' : `Continuation · ${segment.overlap_frames} overlap frames`,
                ),
                section('Opening', segment.opening),
                section('Closing', segment.closing),
                section('Bindings', segment.bindings.map((b) => `${b.role} · ${b.asset_id}`).join('\n') || 'None'),
                section('Writing Skill', `${segment.skill} · ${segment.skill_reason}`),
              ]),
            ]),
          );
        }
        const corrections = data.review?.corrections ?? [];
        const suggestions = data.suggestions ?? [];
        if (corrections.length || suggestions.length) {
          const canFix = submitted.rounds < 2;
          const disabled = !!state.applyError || run.running || !!run.analysis?.running;
          if (corrections.length) {
            children.push(suggestionList(submitted, corrections, true, disabled || !canFix, follow));
            if (!canFix) children.push(section('Correction limit', 'Start a new revision to make further corrections.'));
          }
          const frozen = new Set(segments.map((s) => s.id));
          const available = suggestions.filter((item) => !frozen.has(item.segment_id));
          if (available.length) children.push(suggestionList(submitted, available, false, disabled, follow));
          const locked = suggestions.filter((item) => frozen.has(item.segment_id));
          if (locked.length)
            children.push(
              el('details', { className: 'revision-notes' }, [
                el('summary', { textContent: 'Suggestions for earlier revisions · Read only' }),
                ...locked.map((item) => advice(submitted.before, item)),
              ]),
            );
          if (available.length || corrections.length)
            children.push(
              el('p', { textContent: 'Run another revision with the selected instructions. Review the combined draft before applying.' }),
            );
        }
        element.replaceChildren(style, ...children);
      },
    },
  );
}
