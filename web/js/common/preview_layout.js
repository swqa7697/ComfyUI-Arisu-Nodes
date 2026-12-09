// Keep the native image gallery resizable on nodes with Arisu image controls.
import { app } from '../../../../scripts/app.js';

const NODE_TYPES = ['ArisuLoadImage', 'ArisuPreviewSaveImage', 'ArisuPreviewSaveImageUpscale', 'ArisuResizeImage'];
const MIN_PREVIEW_HEIGHT = 32; // Room for a thumbnail and the native dimensions caption.

function fitSingleImage(preview, node) {
  const drawWidget = preview.drawWidget;
  if (!drawWidget) return;
  preview.drawWidget = function (ctx, options) {
    const images = options.previewImages ?? node.imgs;
    const image = images?.length === 1 ? images[0] : null;
    if (!image?.naturalWidth || !image.naturalHeight || node.isUploading || node.pointerDown) return drawWidget.apply(this, arguments);
    const caption = app.extensionManager.setting.get('Comfy.Node.AllowImageSizeDraw');
    const height = this.computedHeight - (caption ? 15 : 0);
    const scale = Math.min(options.width / image.naturalWidth, height / image.naturalHeight);
    // The native painter already fits smaller previews and owns batch navigation.
    if (!(scale > 1)) return drawWidget.apply(this, arguments);

    node.imageIndex = 0;
    const width = image.naturalWidth * scale;
    const imageHeight = image.naturalHeight * scale;
    const x = (options.width - width) / 2;
    const y = this.y + (height - imageHeight) / 2;
    const transform = ctx.getTransform();
    // Match the native gallery's deferred image paint on GPU-accelerated Chromium.
    queueMicrotask(() => {
      if (!image.naturalWidth || !image.naturalHeight) return;
      ctx.save();
      ctx.setTransform(transform);
      ctx.drawImage(image, x, y, width, imageHeight);
      if (caption) {
        ctx.fillStyle = LiteGraph.NODE_TEXT_COLOR;
        ctx.font = '10px sans-serif';
        ctx.textAlign = 'center';
        ctx.fillText(`${image.naturalWidth} × ${image.naturalHeight}`, options.width / 2, y + imageHeight + 10);
      }
      ctx.restore();
    });
  };
}

app.registerExtension({
  name: 'Arisu.Common.PreviewLayout',
  setup() {
    // Nodes 2.0 sets this minimum inline. The button marker also scopes the
    // rule on frontends that do not expose a node's type on its DOM element.
    const style = document.createElement('style');
    style.textContent = `.lg-node:has([data-arisu-preview-control]) .image-preview { min-height: ${MIN_PREVIEW_HEIGHT}px !important; }`;
    document.head.append(style);
  },
  beforeRegisterNodeDef(nodeType, nodeData) {
    if (!NODE_TYPES.includes(nodeData.name)) return;
    const addCustomWidget = nodeType.prototype.addCustomWidget;
    nodeType.prototype.addCustomWidget = function (widget) {
      if (widget.type === 'button') {
        widget.options ??= {};
        widget.options['data-arisu-preview-control'] = '';
      }
      if (widget.name !== '$$canvas-image-preview' || !widget.computeLayoutSize) return addCustomWidget.apply(this, arguments);
      // A new, controls-only node still opens with a useful preview. A resized or
      // restored node already has room for its image and keeps its chosen height.
      const fitFirstImage = this.size[1] <= this.computeSize()[1];
      const preview = addCustomWidget.apply(this, arguments);
      if (fitFirstImage) this.setSize([this.size[0], this.computeSize()[1]]);
      fitSingleImage(preview, this);
      const computeLayoutSize = preview.computeLayoutSize;
      preview.computeLayoutSize = function () {
        const layout = computeLayoutSize.apply(this, arguments);
        return { ...layout, minHeight: Math.min(layout.minHeight, MIN_PREVIEW_HEIGHT) };
      };
      return preview;
    };
  },
});
