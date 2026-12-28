/**
 * Aurora.
 *
 * Three curtains, each a folded line with light standing on it. The lower edge
 * is sharp and the top fades out, which is what separates an aurora from a
 * coloured cloud, and the rays are noise along the fold rather than along the
 * screen, so they crowd together where the curtain turns away from you.
 */

import { shaderBackground } from "./shader.js";

export default shaderBackground({
  id: "aurora",
  resolution: 0.6,
  warm: 38,
  cool: -62,
  start: 40,
  fragment: `
void main() {
  vec2 p = (gl_FragCoord.xy - 0.5 * uSize) / uSize.y;
  vec3 light = vec3(0.0);
  for (int i = 0; i < 3; i++) {
    float k = float(i);
    float x = p.x * (1.0 + 0.28 * k) + k * 4.7 + uSeed + uTime * 0.012 * (k - 0.8);
    float fold = 0.15 * sin(x * 1.9 + uTime * 0.09 + k * 2.1)
               + 0.07 * sin(x * 4.3 - uTime * 0.13 + k)
               + 0.025 * sin(x * 9.7 + uTime * 0.21);
    float along = x * 7.0 + fold * 26.0;
    float wide = noise(vec2(along, uTime * 0.22 + k * 9.0));
    float fine = noise(vec2(along * 4.1, uTime * 0.5 + k));
    float rays = (0.3 + 0.7 * wide) * (0.5 + 0.5 * fine);
    // Every ray hangs to its own length, so the hem is ragged, not a ribbon.
    float h = p.y - (-0.12 + 0.15 * k + fold) + (wide - 0.5) * 0.055 + (fine - 0.5) * 0.03;
    float tall = 0.16 + 0.34 * noise(vec2(x * 1.7 + uTime * 0.04, k + 3.0));
    float body = smoothstep(-0.028, 0.04, h) * exp(-max(h, 0.0) / tall * 1.9);
    float here = smoothstep(0.22, 0.72, noise(vec2(x * 0.85 - uTime * 0.03, uTime * 0.05 + k * 5.0)));
    vec3 tint = mix(uAccent, uCool, smoothstep(0.02, 0.34, h));
    tint = mix(mix(uAccent, uInk, 0.3 * rays), tint, smoothstep(0.0, 0.06, h));
    tint = mix(tint, uWarm, 0.35 * smoothstep(0.55, 0.9, noise(vec2(x * 1.3, k))));
    light += tint * body * rays * here * (1.6 - 0.3 * k) * (1.0 + 0.9 * uPulse);
  }
  float sky = stars(p, 26.0, 0.07) + 0.7 * stars(p + 3.0, 44.0, 0.09);
  light += mix(uAccent, uInk, 0.7) * sky * 0.55 * smoothstep(-0.5, 0.2, p.y);
  gl_FragColor = lay(light, 1.05);
}`,
});
