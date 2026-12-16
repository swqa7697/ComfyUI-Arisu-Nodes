# MiniMax H3 Motion Context Clip Index

Set `clip_number` to the clip you want to generate, from **1** to **9999**. The node supplies both indices. Clip 1 starts a chain without loading a previous latent.

| Output | Connect to | Clip 1 | Clip 7 |
| --- | --- | ---: | ---: |
| `save_index` (INT) | H3 Motion Context Save Latent → `clip_index` | 1 | 7 |
| `load_index` (INT) | H3 Motion Context Load Latent → `clip_index` | 0 | 6 |

## Use the Chain buttons

For a custom workflow, install [H3 Motion Context](https://github.com/NikoDemon80/ComfyUI-H3-Motion-Context). Put Chain, Save Latent, Load Latent and Clip Index in the same group. Connect both outputs directly as shown above. Use the same chain folder for saving and loading.

- **Run/Re-roll** generates the selected clip again. This replaces the latent in that slot.
- **Approve** advances one clip and queues it.
- **Chain** advances automatically. If clip 1 does not exist, start at 1 to generate it first.
- **Reset** returns to clip 1 and keeps the saved files.

To resume from clip 6, set `clip_number` to **7** and click **Run/Re-roll**. The Chain panel shows **Load 6 / Save 7**.
