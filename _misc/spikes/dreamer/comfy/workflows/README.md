`img2img_depth_sdxl.json` is a draft: it has not been run against a real ComfyUI.
Dreamer would fill in the images (nodes 4 source, 5 depth) and the prompts (2 positive, 3 negative),
plus `seed` and `denoise` (node 9). Checkpoint and ControlNet names (nodes 1, 7) are placeholders;
4 steps at cfg 1.0 assumes a distilled few-step checkpoint.
