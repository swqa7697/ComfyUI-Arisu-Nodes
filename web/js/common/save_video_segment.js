// Arisu Save Video Segment: the CRF range follows the codec, and the take context stays out of the workflow.
//
// `take_context` exists for Director, which writes it into the prompt it submits. The widget
// is hidden and socketless, and its own value is always empty: nothing typed, wired, pasted
// or imported can label a take.
//
// The preview needs no code: the node returns the stock saved-video result.

import { app } from '../../../../scripts/app.js';
import { installCodecCrf } from './video_encoding.js';
import { hideWidget } from './widgets.js';

const NODE_TYPE = 'ArisuSaveVideoSegment';
const CONTEXT = 'take_context';
const LEGACY_LATENT_INPUTS = new Set(['director_latent', 'director_pin_frames', 'director_prompt', 'director_geiru_drop']);

function prepare(node) {
  const context = node.widgets?.find((widget) => widget.name === CONTEXT);
  if (context) {
    context.value = '';
    context.serializeValue = () => '';
    context.options ??= {};
    context.options.socketless = true;
    hideWidget(node, context);
  }
  installCodecCrf(node);
}

app.registerExtension({
  name: 'Arisu.Common.SaveVideoSegment',
  beforeRegisterNodeDef(nodeType, nodeData) {
    if (nodeData.name !== NODE_TYPE) return;
    const configure = nodeType.prototype.configure;
    nodeType.prototype.configure = function (info) {
      // Clipboard links can address sockets by position. Recreate the saved layout until ComfyUI restores those links.
      for (const [slot, input] of (info.inputs ?? []).entries()) {
        if (LEGACY_LATENT_INPUTS.has(input.name) && this.findInputSlot(input.name) < 0) this.inputs.splice(slot, 0, input);
      }
      return configure.apply(this, arguments);
    };
    const configured = nodeType.prototype.onAfterGraphConfigured;
    nodeType.prototype.onAfterGraphConfigured = function () {
      const result = configured?.apply(this, arguments);
      for (let i = this.inputs.length - 1; i >= 0; i--) {
        if (LEGACY_LATENT_INPUTS.has(this.inputs[i].name)) this.removeInput(i);
      }
      return result;
    };
    for (const hook of ['onNodeCreated', 'onConfigure']) {
      const previous = nodeType.prototype[hook];
      nodeType.prototype[hook] = function () {
        const result = previous?.apply(this, arguments);
        prepare(this);
        return result;
      };
    }
  },
});
