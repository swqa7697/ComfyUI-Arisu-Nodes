// A review token and the preview images only live in the owning Workbench session.
import { api } from '../../../../scripts/api.js';
import { closeOnBackdropClick, el } from '../common/dom.js';
import { audioActivityButton } from './agent_activity.js';
import { workbenchRequest } from './agent_settings.js';
import { audioCost, uploadReview, VOICE_STYLE, voicePreview, voiceReview } from './voice_review.js';

const STYLE = `
.arisu-agents.delivery{width:min(780px,96vw);max-height:92dvh;padding:0;border:1px solid var(--border-color,#444);box-sizing:border-box;
 background:var(--comfy-menu-bg,#303030);color:var(--fg-color,#ddd);font:13px/1.5 system-ui,sans-serif;}
.arisu-agents.delivery[open]{display:flex;flex-direction:column;overflow:hidden;}
.delivery :is(header,footer){display:flex;flex-wrap:wrap;gap:10px;padding:12px 18px;align-items:center}
.delivery header{justify-content:space-between;border-bottom:1px solid var(--border-color,#444)}
.delivery footer{justify-content:flex-end;border-top:1px solid var(--border-color,#444)}
.delivery :is(h2,h3,p,figure){margin:0;overflow-wrap:anywhere}
.delivery h2{font-size:16px;font-weight:650;margin-right:auto}.delivery h3{font-size:14px;font-weight:600}
.delivery :is(button,input,textarea){font:inherit;color:inherit;background:var(--comfy-input-bg,#222);border:1px solid var(--border-color,#555);border-radius:5px;min-height:34px;padding:5px 10px;box-sizing:border-box}
.delivery button:disabled{opacity:.5;cursor:default}.delivery button.primary:enabled{border-color:var(--arisu-accent)}
.delivery :focus-visible{outline:2px solid var(--arisu-blue);outline-offset:2px}
.delivery footer strong{font-size:12px;flex:1 1 200px;overflow-wrap:anywhere}
.delivery button{cursor:pointer}.delivery input{width:76px}.delivery label{display:flex;align-items:center;gap:8px;margin-right:auto}
.delivery .review-body{display:grid;grid-template-columns:minmax(0,1fr);gap:14px;padding:16px 18px;overflow:auto;overscroll-behavior:contain}
.delivery .review-body>section{display:grid;gap:4px;min-width:0}
.delivery .review-body section+section{padding-top:12px;border-top:1px solid var(--border-color,#444)}
.delivery .thumbs{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(124px,100%),1fr));gap:12px;margin-top:6px}
.delivery .thumbs img{display:block;width:100%;height:96px;object-fit:contain;background:var(--comfy-input-bg,#222);border-radius:4px}
.delivery figcaption{font-size:12px;margin-top:4px}.delivery .location{color:var(--arisu-blue)}
.delivery .warning{color:var(--arisu-video)}.delivery p:empty{display:none}
.delivery ul{margin:0;padding-left:20px;overflow-wrap:anywhere}.delivery summary{cursor:pointer}
@media(pointer:coarse){.delivery :is(button,input){min-height:44px}}
`;

const stages = {
  audio: 'Voice profile analysis',
  prompt: 'Prompt generation',
  plan: 'Film planning',
  write: 'Segment writing',
  refine: 'Planning a segment revision',
  revise: 'Planning prompt revisions',
  review: 'Checking film continuity',
};
const usesCLI = (backend) => backend === 'codex' || backend === 'grok';
const text = (tag, textContent, className = '') => el(tag, { textContent, className });
function phase(job) {
  return (
    (stages[job.phase] ?? job.phase ?? '').replaceAll('_', ' ') +
    (job.segment_index ? ` · ${job.segment_index} of ${job.segment_count}` : '')
  );
}
export function usageSummary(job, backend) {
  const reported = job.usage;
  const details = [];
  const audio = job.audio;
  if (audio?.calls_started) {
    details.push(`Audio · ${audio.calls_completed} of ${audio.calls_started} completed · ${Number(audio.seconds.toFixed(3))} s`);
    const usage = audio.usage;
    if (usage.prompt_tokens != null) details.push(`${usage.prompt_tokens} input · ${usage.completion_tokens} output tokens`);
    details.push(audioCost(usage.cost, usage.currency));
    if (audio.uncertain) details.push('An audio attempt may have incurred charges.');
  }
  if (job.calls_started) {
    const unit = job.cross_backend ? 'step' : usesCLI(backend) ? 'CLI task' : 'call';
    details.push(
      `${audio ? 'Writing · ' : ''}${job.calls_completed} of ${job.calls_started} ${unit}${job.calls_started === 1 ? '' : 's'} completed`,
    );
  }
  if (reported?.prompt_tokens != null) details.push(`${reported.prompt_tokens} input · ${reported.completion_tokens} output tokens`);
  const costs = reported?.costs ?? (reported?.cost != null ? { [reported.currency]: reported.cost } : {});
  for (const [currency, cost] of Object.entries(costs)) {
    details.push(`${currency} ${cost} from ${reported.incomplete_cost ? 'priced calls only' : 'reported usage'}`);
  }
  if (audio && job.calls_started && (reported?.incomplete_cost || usesCLI(backend))) details.push('Writing cost unknown');
  if (job.uncertain) details.push('The service may have charged this attempt.');
  return details.join(' · ');
}

export function generationProgress(job, message, usage) {
  const stage = job.state === 'generating' ? phase(job) : '';
  return [stage || message, usage].filter(Boolean).join(' · ');
}

function estimateText(estimate, local) {
  if (local) return 'Local generation · No remote inference fee';
  if (!estimate) return 'Cost unavailable';
  const { currency, amount, pricing, lower_amount } = estimate;
  const range = lower_amount != null && lower_amount !== amount ? `${lower_amount}–${amount}` : amount;
  const rates = pricing
    ? `Rates per million tokens · ${pricing.input_per_million} input · ${pricing.output_per_million} output${pricing.effective_date ? ` · ${pricing.effective_date}` : ''}`
    : '';
  return [`Estimated cost · ${currency} ${range}`, rates, 'Estimates are approximate. The call limit does not guarantee a price.']
    .filter(Boolean)
    .join(' · ');
}

function previews(images, job, owner, dialog) {
  const grid = el('div', { className: 'thumbs' });
  const urls = [];
  const controller = new AbortController();
  const queue = images.map((image, index) => {
    const label = [
      `${index + 1}. ${image.role.replaceAll('_', ' ')}`,
      image.resource_id !== image.role && image.resource_id,
      Number.isFinite(image.timestamp) && `${Number(image.timestamp.toFixed(3))} s`,
    ]
      .filter(Boolean)
      .join(' · ');
    const img = el('img', { alt: label });
    grid.append(el('figure', {}, [img, text('figcaption', label)]));
    return { img, id: image.id };
  });
  async function load() {
    while (queue.length && dialog.open) {
      const { id, img } = queue.shift();
      try {
        const response = await api.fetchApi(`/arisu/workbench/jobs/${job}/preview/${encodeURIComponent(id)}`, {
          headers: { 'X-Arisu-Owner': owner },
          cache: 'no-store',
          signal: controller.signal,
        });
        if (!response.ok) throw new Error();
        const data = await response.blob();
        if (!dialog.open) return;
        const url = URL.createObjectURL(data);
        urls.push(url);
        img.src = url;
      } catch {
        img.alt = 'Preview unavailable';
      }
    }
  }
  dialog.addEventListener('close', () => {
    controller.abort();
    for (const url of urls) URL.revokeObjectURL(url);
  });
  queueMicrotask(() => {
    for (let i = 0; i < 4; i++) void load();
  });
  return grid;
}

function writingReview(run, job, dialog, time) {
  const { review } = job;
  const local = run.backend === 'native';
  const cli = usesCLI(run.backend);
  const { calls, images, documents } = review;
  const proposed = calls.maximum - (job.calls_started || 0);
  const unit = cli ? 'CLI task' : 'call';
  const limit = el('input', {
    type: 'number',
    ariaLabel: job.cross_backend ? 'Total step limit' : cli ? 'CLI task limit' : 'Call limit',
    min: (job.calls_started || 0) + 1,
    max: calls.maximum,
    value: calls.maximum,
    step: 1,
    required: true,
  });
  const budget = el('section', {}, [
    text(
      'h3',
      job.cross_backend
        ? `${proposed} ${unit}${proposed === 1 ? '' : 's'} in this approval · ${calls.maximum} total step${calls.maximum === 1 ? '' : 's'}`
        : cli
          ? `${calls.maximum} CLI tasks maximum`
          : `${calls.expected} expected ${calls.expected === 1 ? 'call' : 'calls'} · ${calls.maximum} maximum`,
    ),
    text('p', usageSummary(job, run.backend)),
    text(
      'p',
      review.input_tokens != null
        ? `Estimated input per call ${review.input_tokens} · Output reserve ${review.output_tokens} · Context ${review.context_tokens} tokens`
        : '',
    ),
    text(
      'p',
      cli ? 'One CLI task can use multiple model calls.' : (job.calls_started ? 'Remaining · ' : '') + estimateText(review.estimate, local),
    ),
    text('p', review.stage === 'plan' ? 'The director plans the film, then a separate writer drafts each segment.' : ''),
    text('p', review.stage === 'refine' ? 'The director revises the plan, then a writer drafts the selected segment.' : ''),
    text('p', review.stage === 'revise' ? 'The director reads the full film. Review the selected writers before they start.' : ''),
    text(
      'p',
      review.stage === 'review'
        ? 'The director checks the proposed film for conflicts and suggests corrections. This step changes no prompts.'
        : '',
    ),
    time,
  ]);
  const disclosure = [
    review.notes && 'Reference notes',
    review.previous_prompt && 'Previous prompt',
    job.director_tail_frames && 'Predecessor footage',
  ].filter(Boolean);
  const positions = new Map(images.map((item, index) => [item.id, index + 1]));
  const segments = (review.segments ?? []).map((item) => {
    const delivery = (item.images ?? []).map((id) => positions.get(id)).join(', ');
    const summary = `${item.id} · ${item.skill} · ${item.selected} of ${item.prepared} images`;
    const segment = text('li', delivery ? `${summary} · Order ${delivery}` : summary);
    if (item.audio) segment.append(...item.audio.map(voicePreview));
    return segment;
  });
  const omitted = review.prepared - images.length;
  const count = cli ? `${images.length} images` : `${images.length} of ${review.prepared} images · ${review.max_images} slots per call`;
  const materials = el('section', {}, [
    text('h3', 'Included material'),
    ...(review.warnings ?? []).map((warning) => text('p', warning, 'warning')),
    ...(review.audio_preview ?? []).map(voicePreview),
    ...(job.audio && review.stage === 'write'
      ? [text('p', 'The film plan and previous prompts may also mention voices. Each segment receives only its bound voice profiles.')]
      : []),
    ...(segments.length
      ? [el('details', { open: segments.length <= 8 }, [text('summary', `Segment writers (${segments.length})`), el('ul', {}, segments)])]
      : []),
    ...(run.directorSubmission?.previousSegment && job.director_tail_frames === false
      ? [text('p', 'No predecessor footage is available. This revision uses the film plan.', 'warning')]
      : []),
    text('p', [run.directorSubmission ? 'Film context' : 'Prompt requirements and settings', ...disclosure].join(' · ')),
    ...(documents.length
      ? [
          el('details', {}, [
            text('summary', `Skill documents (${documents.length})`),
            el(
              'ul',
              {},
              documents.map((item) => text('li', item)),
            ),
          ]),
        ]
      : []),
    text(
      'p',
      count + (omitted ? ` · ${omitted} temporal sample${omitted === 1 ? '' : 's'} omitted to fit the model` : ''),
      omitted ? 'warning' : '',
    ),
    ...(images.length ? [previews(images, run.job, run.authorization, dialog)] : []),
  ]);
  return { limit, budget, materials };
}

export function reviewTitle(job) {
  if (job.review.stage === 'audio_result') return 'Review analysis';
  if (job.review.stage === 'audio') return 'Review audio';
  if (job.state === 'retry_available') return 'Review retry';
  return job.state === 'awaiting_revised_approval' ? 'Review changes' : 'Review inputs';
}

export function reviewDelivery(run, cancel, scrollTop = 0) {
  const job = run.review;
  if (
    !job ||
    run.preview?.open ||
    run.cancelling ||
    run.disposed ||
    run.accepted === job.review.revision ||
    run.pendingRevision === job.review.revision
  )
    return;
  const { review } = job;
  const retry = job.state === 'retry_available';
  const uploading = review.stage === 'audio';
  const results = review.stage === 'audio_result';
  const local = run.backend === 'native';
  const cli = usesCLI(run.backend);
  const heading = reviewTitle(job);
  const epoch = run.epoch;
  const dialog = el('dialog', { className: 'arisu-agents delivery', ariaLabel: heading });
  run.preview = dialog;
  const error = el('p', { role: 'alert', className: 'warning review-error' });
  const time = el('p');
  const approve = el('button', { textContent: results ? 'Done' : retry ? 'Approve retry' : 'Approve and generate', className: 'primary' });
  const valid = () =>
    run.epoch === epoch && run.running && !run.disposed && !run.cancelling && run.review?.review.revision === review.revision;
  const live = () => valid() && dialog.open && run.preview === dialog && run.pendingRevision !== review.revision;
  const body = el('div', { className: 'review-body' });
  const upload = uploading ? uploadReview(run, review, retry, approve) : null;
  const where = uploading || results ? 'Audio service' : cli ? 'Docker CLI' : local ? 'Local model' : 'Remote API';
  const writing = upload || results ? null : writingReview(run, job, dialog, time);
  const limit = writing?.limit;
  const voices =
    !upload && review.audio
      ? voiceReview(run, review, live, approve, async (edits) => {
          error.textContent = '';
          run.pendingRevision = review.revision;
          try {
            const result = await workbenchRequest(`/jobs/${run.job}/review-audio`, { revision: review.revision, edits }, run.authorization);
            if (!valid()) return;
            if (!result.review?.revision || result.review.revision === review.revision) throw new Error('Unable to update the preview.');
            run.review = { ...job, review: result.review };
            run.voiceEdits = null;
            if (!dialog.open) return;
            const position = body.scrollTop;
            run.preview = null;
            dialog.close();
            reviewDelivery(run, cancel, position);
          } catch (failure) {
            if (valid()) error.textContent = failure.message;
          } finally {
            if (run.pendingRevision === review.revision) run.pendingRevision = null;
          }
        })
      : null;
  approve.onclick = async () => {
    if (approve.disabled || !live() || (limit && !limit.reportValidity())) return;
    run.pendingRevision = review.revision;
    const fields = (upload ?? voices)?.element;
    if (fields) fields.disabled = true;
    approve.disabled = true;
    error.textContent = '';
    try {
      const decision = { revision: review.revision };
      if (upload) decision.audio_ids = upload.ids();
      if (limit) decision.maximum_calls = Number(limit.value);
      await workbenchRequest(`/jobs/${run.job}/${retry ? 'retry' : 'approve'}`, decision, run.authorization);
      if (valid()) {
        run.accepted = review.revision;
        if (run.reviewButton) run.reviewButton.disabled = true;
      }
      dialog.close();
    } catch (failure) {
      if (!valid()) return;
      error.textContent = failure.message;
      approve.disabled = false;
      if (fields) fields.disabled = false;
    } finally {
      if (run.pendingRevision === review.revision) run.pendingRevision = null;
    }
  };
  body.append(
    el('section', {}, [
      text('h3', results && !review.model ? 'Saved analysis' : `${where} · ${review.model}`),
      text('p', review.destination ?? '', 'location'),
      text(
        'p',
        results
          ? 'Save each result you want to keep in the workflow. Done ends this review without starting a writing job.'
          : upload
            ? stages.audio
            : phase(job) || stages[review.stage],
      ),
      ...(!upload && job.audio && cli ? [text('p', 'The CLI provider receives the reviewed text.')] : []),
      ...(review.effort ? [text('p', `${local ? 'Thinking' : 'Reasoning effort'} · ${review.effort}`)] : []),
      text('p', review.reason || job.error || '', 'warning'),
    ]),
    ...(writing ? [writing.budget] : [text('p', usageSummary(job, run.backend)), time]),
    ...(upload ? [upload.element] : []),
    ...(voices ? [voices.element] : []),
    ...(writing ? [writing.materials] : []),
  );
  dialog.append(
    el('style', { textContent: STYLE + VOICE_STYLE }),
    el('header', {}, [
      text('h2', heading),
      ...audioActivityButton(run),
      el('button', { textContent: 'Close', onclick: () => dialog.close() }),
    ]),
    body,
    el('footer', {}, [
      error,
      ...(upload ? [upload.estimate] : []),
      ...(limit ? [el('label', {}, [text('span', limit.ariaLabel), limit])] : []),
      el('button', { textContent: 'Cancel job', onclick: () => cancel(run) }),
      ...(voices ? [voices.update] : []),
      approve,
    ]),
  );
  dialog.update = (remaining) => {
    time.textContent = Number.isFinite(remaining) ? `Review expires in ${Math.ceil(remaining)} seconds.` : '';
  };
  dialog.update(review.expires_in);
  dialog.addEventListener('keydown', (event) => event.stopPropagation());
  closeOnBackdropClick(dialog);
  dialog.onclose = () => {
    dialog.remove();
    // A keyboard shortcut can reopen the review before this close event is delivered.
    if (run.preview !== dialog) return;
    run.preview = null;
    if (valid() && run.accepted !== review.revision) run.reviewButton?.focus();
  };
  document.body.append(dialog);
  dialog.showModal();
  body.scrollTop = scrollTop;
}
