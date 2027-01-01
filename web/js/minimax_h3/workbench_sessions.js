import { api } from '../../../../scripts/api.js';
import { app } from '../../../../scripts/app.js';
import { el } from '../common/dom.js';
import { observeWorkflowLoads } from '../common/selection_context.js';
import { audioActivityButton } from './agent_activity.js';
import { generationProgress, reviewDelivery, reviewTitle, usageSummary } from './agent_review.js';
import { workbenchRequest } from './agent_settings.js';
import { executionTarget } from './settings_broadcast.js';
import { audioAnalysis } from './voice_profile.js';

function identity() {
  const bytes = globalThis.crypto.getRandomValues(new Uint8Array(24));
  return Array.from(bytes, (value) => value.toString(16).padStart(2, '0')).join('');
}
// Analysis shares the workflow lifetime and owner with writing, but never its draft, usage or activity.
export const currentJob = (run) => run?.analysis ?? run;

export function generationTime(run) {
  if (run.elapsedMs == null) return '';
  const seconds = Math.floor(run.elapsedMs / 1000);
  const minutes = Math.floor(seconds / 60);
  const duration =
    minutes < 60
      ? `${minutes}:${String(seconds % 60).padStart(2, '0')}`
      : `${Math.floor(minutes / 60)}:${String(minutes % 60).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}`;
  return `${run.backend === 'audio' ? 'Analysis' : 'Agent'} time ${duration}${run.timingUnavailable ? ' (updates unavailable)' : ''}`;
}

export function workbenchSessions(nodes, render, notify, messages, onComplete) {
  // Sessions belong to frontend workflow objects, never serialized workflow IDs or node objects.
  const sessions = new Map();
  const views = new Set();
  let loading = false;
  let loadOwner = null;
  let sessionTimer;

  function workflowOwner() {
    return loading ? loadOwner : (app.extensionManager?.workflow?.activeWorkflow ?? app.rootGraph ?? app.graph);
  }

  function bindSession(node) {
    const state = nodes.get(node);
    if (!state || loading || !node.graph) return;
    let target;
    try {
      target = executionTarget(node);
    } catch {
      return;
    }
    if (!target) return;
    const owner = workflowOwner();
    let owned = sessions.get(owner);
    if (!owned) {
      owned = new Map();
      sessions.set(owner, owned);
    }
    let run = owned.get(target.id);
    if (!run && state.run?.owner === owner && !state.run.disposed) {
      run = state.run;
      owned.delete(run.key);
      run.key = target.id;
      owned.set(target.id, run);
    }
    if (!run) {
      run = { epoch: 0, workflow: identity(), running: false, draft: '', hasOutput: false, status: '', owner, key: target.id };
      owned.set(target.id, run);
    }
    if (state.run && state.run !== run && state.run.node === node) state.run.node = null;
    state.run = run;
    run.node = node;
    if (!sessionTimer) sessionTimer = setInterval(reapSessions, 1500);
    sessionTimer.unref?.();
  }

  function updateRun(run) {
    const session = nodes.get(run.node)?.run;
    if (session === run || session?.analysis === run) render(run.node);
    run.activity?.refreshOutput();
  }

  function cancellingStatus(run) {
    return run.backend === 'api' || run.backend === 'audio' ? 'Cancelling… A sent request may incur charges.' : 'Cancelling…';
  }

  async function cancelGeneration(run) {
    if (run.cancelling) return;
    run.cancelling = true;
    run.preview?.close();
    run.status = cancellingStatus(run);
    updateRun(run);
    if (!run.job) return;
    const epoch = run.epoch;
    try {
      await workbenchRequest('/release', { id: run.job }, run.authorization);
    } catch (error) {
      if (run.disposed || run.epoch !== epoch || !run.running) return;
      run.cancelling = false;
      run.status = error.message;
      notify('error', error.message);
      updateRun(run);
    }
  }

  function refreshProgress(run) {
    const state = nodes.get(run.node);
    if (currentJob(state?.run) === run) {
      if (state.statusElement?.textContent !== run.status) state.statusElement.textContent = run.status;
      const time = generationTime(run);
      if (state.timeElement) state.timeElement.textContent = time ? ` · ${time}` : '';
    }
    run.activity?.refreshOutput();
  }

  function disposeSession(run) {
    run.epoch++;
    run.disposed = true;
    run.running = false;
    run.activity?.close();
    run.preview?.close();
    if (run.analysis) {
      run.analysis.disposed = true;
      run.analysis.activity?.close();
      run.analysis.preview?.close();
    }
    if (run.authorization) void workbenchRequest('/release', { workflow: run.workflow, owner: run.authorization }).catch(() => {});
    sessions.get(run.owner)?.delete(run.key);
  }

  function reapSessions() {
    if (loading) return;
    const manager = app.extensionManager?.workflow;
    const open = manager?.openWorkflows;
    for (const [owner, owned] of sessions) {
      if (Array.isArray(open) && owner !== manager.activeWorkflow && !open.includes(owner)) {
        for (const run of owned.values()) disposeSession(run);
      }
      if (!owned.size) sessions.delete(owner);
    }
    if (!sessions.size) {
      clearInterval(sessionTimer);
      sessionTimer = null;
    }
  }

  globalThis.addEventListener?.('pagehide', () => {
    for (const owned of sessions.values()) for (const run of owned.values()) disposeSession(run);
    reapSessions();
  });

  observeWorkflowLoads({
    before(_current, target) {
      loading = true;
      loadOwner = target;
      for (const owned of sessions.values())
        for (const run of owned.values()) {
          run.activity?.close();
          run.analysis?.activity?.close();
          currentJob(run).preview?.close();
        }
    },
    after(active, succeeded) {
      loading = false;
      // A failed or imported load cannot borrow a previous workflow's runtime state.
      if (!succeeded || !loadOwner) {
        const owned = sessions.get(active);
        if (owned) for (const run of owned.values()) disposeSession(run);
      }
      for (const node of views) {
        bindSession(node);
        render(node);
      }
      const owned = sessions.get(active);
      if (owned) for (const run of owned.values()) if (!run.node || !views.has(run.node)) disposeSession(run);
      loadOwner = null;
      reapSessions();
    },
  });

  function wait(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  function audioButton(run) {
    const activity = audioActivityButton(run);
    run.audioButton = activity[0];
    return activity;
  }

  function reviewButton(run) {
    if (!run.review || run.cancelling || run.accepted === run.review.review.revision) {
      run.reviewButton = null;
      return [];
    }
    const button = el('button', {
      textContent: reviewTitle(run.review),
      className: 'review',
      onclick: () => reviewDelivery(run, cancelGeneration),
    });
    run.reviewButton = button;
    return [button];
  }

  function showReview(run, job) {
    const waiting =
      ['awaiting_approval', 'awaiting_revised_approval', 'retry_available'].includes(job.state) &&
      job.review &&
      job.review.revision !== run.accepted;
    const previous = run.review?.review.revision;
    run.review = waiting ? job : null;
    if (previous === run.review?.review.revision) {
      if (waiting) run.preview?.update(job.review.expires_in);
      return;
    }
    run.selectedUploads = null;
    run.voiceEdits = null;
    run.preview?.close();
    // The native close event runs later. A new revision can already be waiting.
    run.preview = null;
    updateRun(run);
    if (!waiting) return;

    // Only defer a newly arrived review. Polls must not reopen one the user dismissed.
    const { node, epoch } = run;
    const { revision } = job.review;
    function present() {
      if (!node || loading || run.owner !== workflowOwner() || run.node !== node) return;
      if (run.epoch !== epoch || run.review?.review.revision !== revision) return;
      const editor = run.backend === 'audio' && run.activity?.open ? run.activity : nodes.get(node)?.dialog;
      if (editor?.open) editor.addEventListener('close', present, { once: true });
      else if (!document.querySelector?.('dialog[open]')) reviewDelivery(run, cancelGeneration);
    }
    present();
  }

  async function reserve(route, submission) {
    const result = await workbenchRequest(route, submission);
    if (!result.id) throw new Error('The server did not return a job ID.');
    return result;
  }

  function analyze(node, workbench, sources, verify) {
    return submit(node, sources, { workbench, verify });
  }

  function generate(node, capture, sources) {
    return submit(node, sources, { capture });
  }

  async function submit(node, sources, { capture, workbench, verify }) {
    const analyzing = !!workbench;
    bindSession(node);
    const session = nodes.get(node)?.run;
    if (!session || currentJob(session).running) return;
    session.activity?.close();
    session.analysis?.activity?.close();
    session.analysis = null;
    if (analyzing) {
      session.authorization ??= identity();
      session.analysis = {
        epoch: 0,
        workflow: session.workflow,
        authorization: session.authorization,
        owner: session.owner,
        key: session.key,
        // The frontend can rebuild the node during Undo or a tab switch.
        get node() {
          return session.node;
        },
      };
    }
    const run = currentJob(session);
    run.epoch++;
    run.draft = '';
    run.hasOutput = false;
    run.activityJob = null;
    run.review = null;
    run.accepted = null;
    run.hasAudio = false;
    run.voiceEdits = null;
    run.verifyVoiceSource = run.submittedVoices = run.refreshVoices = null;
    run.backend = null;
    run.usage = '';
    run.running = true;
    run.cancelling = false;
    run.elapsedMs = null;
    run.timingUnavailable = false;
    run.status = analyzing ? 'Preparing audio…' : 'Preparing workflow…';
    const epoch = run.epoch;
    const current = () => !run.disposed && run.epoch === epoch;
    let terminal = false;
    try {
      // Snapshot the selected action before any asynchronous preparation.
      const audio = audioAnalysis(nodes.get(node), sources);
      run.hasAudio = analyzing || !!audio.writing;
      if (run.hasAudio) {
        // Include skipped records in the conflict check when replacing a saved selection.
        run.submittedVoices = audio.saved;
        run.refreshVoices = () => updateRun(run);
      }
      if (analyzing) run.verifyVoiceSource = verify;
      const captured = analyzing ? { node_id: run.key, workbench, ...audio.request() } : capture(node, run);
      updateRun(run);
      const payload = captured?.then ? await captured : captured;
      if (!current() || run.cancelling) {
        run.status = analyzing ? 'Audio analysis cancelled' : 'Generation cancelled';
        return;
      }
      run.started = true;
      if (!analyzing && audio.writing) payload.options.audio_analysis = audio.writing;
      if (run.hasAudio) run.audioNodeId = payload.node_id;
      run.backend = analyzing ? 'audio' : payload.options.agent;
      run.authorization ??= identity();
      const submission = {
        ...payload,
        workflow: run.workflow,
        client_id: api.clientId,
        owner: run.authorization,
        submission_id: identity(),
      };
      // Recover the reservation by submission ID. Never repeat an approval or a model request.
      const route = analyzing ? '/analyze-audio' : '/generate';
      const response = await reserve(route, submission).catch((error) => {
        if (error.status || !current() || run.cancelling) throw error;
        return reserve(route, submission);
      });
      if (!current()) {
        void workbenchRequest('/release', { id: response.id }, run.authorization).catch(() => {});
        return;
      }
      run.job = response.id;
      if (!analyzing) run.activityJob = response.id;
      if (run.cancelling) {
        run.cancelling = false;
        await cancelGeneration(run);
      }
      while (current()) {
        const beforePoll = run.review?.review.revision;
        const response = await api
          .fetchApi(`/arisu/workbench/jobs/${run.job}`, { headers: { 'X-Arisu-Owner': run.authorization }, cache: 'no-store' })
          .catch(() => null);
        if (!current()) return;
        if (!response || response.status >= 500) {
          run.timingUnavailable = true;
          run.status = analyzing ? 'Reconnecting to audio analysis…' : 'Reconnecting to generation…';
          refreshProgress(run);
          await wait(1500);
          continue;
        }
        if (!response.ok) throw new Error(analyzing ? 'Audio analysis is unavailable.' : 'Generation job is unavailable.');
        const job = await response.json();
        if (!current()) return;
        // A freshly compiled voice preview supersedes a poll already in flight.
        if (beforePoll !== run.review?.review.revision) continue;
        run.backend = job.backend ?? run.backend;
        // Saved results and cache hits have no service call or reasoning to display.
        if (analyzing && !run.activityJob && job.audio?.calls_started) {
          run.activityJob = run.job;
          updateRun(run);
        }
        if (analyzing && !run.cacheCleared && (job.audio?.calls_completed || job.review?.audio?.some((row) => row.cached)))
          session.hasAudioCache = true;
        run.timingUnavailable = false;
        if (Number.isFinite(job.generation_elapsed_ms) && job.generation_elapsed_ms >= 0) run.elapsedMs = job.generation_elapsed_ms;
        terminal = ['complete', 'failed', 'cancelled'].includes(job.state);
        if (run.cancelling && !terminal) run.status = cancellingStatus(run);
        else if (job.review?.stage === 'audio_result') run.status = 'Review and save audio analysis';
        else if (job.review?.stage === 'audio') run.status = 'Review audio before upload';
        else
          run.status =
            {
              preparing: analyzing ? 'Preparing audio…' : 'Loading motion context…',
              preparing_media: 'Preparing selected references…',
              generating: analyzing ? 'Analyzing audio…' : messages.generating,
              awaiting_approval: 'Review inputs before generation',
              awaiting_revised_approval: 'Review changes before continuing',
              retry_available: 'A retry needs your approval',
              complete: analyzing ? 'Audio review finished' : 'Output ready to apply',
              cancelled: analyzing ? 'Audio analysis cancelled' : 'Generation cancelled',
            }[job.state] ?? job.state;
        run.usage = usageSummary(job, run.backend);
        if (!run.cancelling || terminal) run.status = generationProgress(job, job.error || run.status, run.usage);
        showReview(run, job);
        if (job.state === 'complete') {
          if (analyzing) break;
          onComplete?.(run, job);
          run.draft = job.draft;
          run.hasOutput = true;
          notify('success', messages.ready);
          break;
        }
        if (job.state === 'cancelled') break;
        if (job.state === 'failed') throw new Error(run.status);
        refreshProgress(run);
        await wait(750);
      }
    } catch (error) {
      if (current()) {
        run.timingUnavailable = !terminal;
        run.status = error.message;
        notify('error', error.message);
      }
    } finally {
      if (current()) {
        run.running = false;
        run.preview?.close();
        run.review = null;
        run.verifyVoiceSource = run.submittedVoices = run.refreshVoices = null;
        run.voiceEdits = null;
        run.job = null;
        updateRun(run);
      }
    }
  }

  function remove(node) {
    views.delete(node);
    const run = nodes.get(node)?.run;
    if (run?.node === node) {
      run.node = null;
      if (!loading) disposeSession(run);
    }
    reapSessions();
  }

  function resetSession(node) {
    const run = nodes.get(node)?.run;
    if (run?.node !== node) return;
    disposeSession(run);
    run.node = null;
    bindSession(node);
  }
  return { bindSession, views, updateRun, generate, analyze, cancelGeneration, resetSession, reviewButton, audioButton, remove };
}
