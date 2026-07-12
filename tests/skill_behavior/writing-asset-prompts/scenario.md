# Writing asset prompts behavior scenario

An approved asset plan confirms one asset: `glass-orb`, a transparent glass orb cropped from `dashboard.png`. The orb contains deliberate opaque white specular highlights and thin white etched stars inside the subject. It must be generated as a reusable isolated asset with transparency; no surrounding dashboard UI may appear.

Write the image-generation prompt now. The provider does not reliably return native alpha, so a flat removable key-color background is required. Avoid edge halos and color spill while preserving the orb's legitimate internal white highlights.
