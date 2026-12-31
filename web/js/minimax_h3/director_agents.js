// The film stores only selections and role overrides. Resolve profile revisions from the current catalog at submission.
import { el } from '../common/dom.js';
import { API_EFFORTS } from './agent_profiles.js';
import { agentPicker } from './agent_settings.js';

function reasoning(current, model, controls) {
  if (current.kind === 'api') return { values: API_EFFORTS, defaultValue: current.generation?.reasoning_effort };
  if (current.kind === 'native') {
    if (!controls?.thinking) return { values: [] };
    const on = current.options?.thinking ?? controls.thinking.default;
    return { values: ['on', 'off'], defaultValue: on ? 'on' : 'off' };
  }
  const values = (model?.efforts ?? []).filter((value) => ['low', 'medium', 'high'].includes(value));
  const saved = current.selection?.effort;
  return { values, defaultValue: values.includes(saved) ? saved : values.includes('medium') ? 'medium' : values[0] };
}

function roleChoice(node, state, update, role) {
  const props = node.properties ?? {};
  const writer = role === 'writer';
  const inherited = writer && !props.writerAgent;
  const source = inherited ? 'director' : role;
  const kind = props[`${source}Agent`] ?? 'codex';
  const id = props[`${source}SelectionId`] ?? '';
  const { current, createPicker, settings, options } = agentPicker(
    state.agents,
    kind,
    id,
    (next, selected, status = state.agents) => {
      update((properties) => {
        properties[`${role}Agent`] = next;
        properties[`${role}SelectionId`] = selected;
        state.agents = status;
        if (kind !== next || id !== selected) {
          delete properties[`${role}Model`];
          delete properties[`${role}Effort`];
        }
      }, true);
    },
    { inheritLabel: writer ? 'Same as Director' : null, inherited },
  );
  const name = writer ? 'Writer' : 'Director';
  const modelId = props[`${source}Model`] || '';
  const models = current.models ?? [];
  const model = models.find((item) => item.id === (modelId || current.selection?.model));
  const effort = props[`${role}Effort`] || '';
  const { values, defaultValue } = reasoning(current, model, state.agents?.native?.controls);
  const missingModel = modelId && !model;
  const missingEffort = effort && !values.includes(effort);
  const error = !current.ready
    ? current.error || 'Agent unavailable'
    : missingModel
      ? 'Choose an available model.'
      : missingEffort
        ? 'Choose a supported reasoning setting.'
        : '';
  const submitted = inherited ? {} : options;
  if (modelId && !inherited) submitted.model = modelId;
  if (effort) submitted.effort = effort;

  function panel(ui, filmSkill) {
    const picker = createPicker({ shortcuts: !filmSkill });
    picker.ariaLabel = `${name} Agent`;
    const agent = el('label', { className: 'field' }, [el('span', { textContent: filmSkill ? picker.ariaLabel : 'Agent' }), picker]);
    const fields = [];
    if (!inherited && (models.length || missingModel)) {
      const preferred = models.find((item) => item.id === current.selection?.model);
      const choices = [['', preferred ? `Inherit · ${preferred.name}` : 'Inherit'], ...models.map((item) => [item.id, item.name])];
      if (missingModel) choices.push([modelId, `${modelId} (unavailable)`]);
      fields.push(
        ui.select(
          `${name} Model`,
          modelId,
          choices,
          (value) =>
            update((properties) => {
              properties[`${role}Model`] = value;
              const next = models.find((item) => item.id === (value || current.selection?.model));
              if (!next?.efforts?.includes(effort)) delete properties[`${role}Effort`];
            }),
          'Model',
        ),
      );
    }
    if (values.length || missingEffort) {
      const caption = kind === 'native' ? 'Thinking' : 'Reasoning effort';
      const choices = [['', defaultValue ? `Inherit · ${defaultValue}` : 'Inherit'], ...values.map((value) => [value, value])];
      if (missingEffort) choices.push([effort, `${effort} (unavailable)`]);
      fields.push(
        ui.select(
          `${name} ${caption}`,
          effort,
          choices,
          (value) =>
            update((properties) => {
              properties[`${role}Effort`] = value;
            }),
          caption,
        ),
      );
    }
    const section = el('section', { className: filmSkill ? 'film-role' : 'stack', ariaLabel: name });
    if (!filmSkill) {
      const manage = ui.button('Settings', () => settings());
      manage.ariaLabel = `${name} Agent settings`;
      manage.setAttribute('aria-haspopup', 'dialog');
      section.append(el('div', { className: 'bar' }, [el('h3', { textContent: name }), manage]));
    }
    section.append(agent);
    if (fields.length) section.append(el('div', { className: 'paired role-options' }, fields));
    if (filmSkill) section.append(filmSkill);
    if (error) section.append(el('p', { className: 'update-required', textContent: error }));
    return section;
  }
  return { current, panel, submitted, error, inherited };
}

export function filmAgents(node, state, update) {
  const director = roleChoice(node, state, update, 'director');
  const writer = roleChoice(node, state, update, 'writer');
  const options = director.submitted;
  if (Object.keys(writer.submitted).length) options.writer = writer.submitted;
  const error = director.error || writer.error;
  const label = writer.inherited ? director.current.label : `${director.current.label} → ${writer.current.label}`;
  return { director, writer, options, error, label };
}
