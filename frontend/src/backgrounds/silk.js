/**
 * Silk.
 *
 * Cloth with no cloth in it. The plane is folded back into itself a few times
 * with sines, and what gets drawn is the slope of the result: the folds that
 * face the light catch it along a thin line and fall away softly behind.
 */

import { shaderBackground } from "./shader.js";

export default shaderBackground({
  id: "silk",
  resolution: 0.6,
  warm: 28,
  cool: -40,
  start: 30,
  fragment: `
// The height of the cloth. Long along one diagonal and short across it, so it
// hangs in folds instead of in puddles.
float cloth(vec2 p, float t) {
  vec2 q = vec2(p.x * 0.92 + p.y * 0.52, (p.y * 0.92 - p.x * 0.52) * 2.3);
  q.y += 0.42 * sin(q.x * 1.25 + t + uSeed) + 0.2 * sin(q.x * 2.7 - t * 1.3 + 1.7);
  q.x += 0.35 * sin(q.y * 0.9 - t * 0.7 + 0.6);
  q.y += 0.2 * sin(q.x * 3.1 + q.y * 1.2 + t * 0.9 + 4.0);
  float broad = sin(q.y * 1.9 + 0.5 * sin(q.x * 1.6 + t));
  float pleat = sin(q.y * 5.1 + 1.4 * sin(q.x * 1.1 - t * 0.6) + broad * 1.3);
  return broad * 0.62 + pleat * 0.24 * (0.55 + 0.45 * sin(q.x * 0.8 + t * 0.5));
}
void main() {
  vec2 p = (gl_FragCoord.xy - 0.5 * uSize) / uSize.y;
  float t = uTime * 0.11;
  float e = 0.004;
  float f = cloth(p, t);
  vec2 slope = vec2(cloth(p + vec2(e, 0.0), t) - f, cloth(p + vec2(0.0, e), t) - f) / e;
  vec3 n = normalize(vec3(-slope * 0.34, 1.0));
  vec3 lamp = normalize(vec3(-0.45, 0.75, 0.62));
  vec3 rim = normalize(vec3(0.8, -0.45, 0.35));
  float facing = max(0.0, dot(n, lamp));
  float sheen = pow(max(0.0, dot(n, normalize(lamp + vec3(0.0, 0.0, 1.0)))), 26.0);
  float back = pow(max(0.0, dot(n, rim)), 2.4);
  vec3 tint = mix(uCool, uAccent, smoothstep(-0.75, 0.3, f));
  tint = mix(tint, uWarm, 0.4 * smoothstep(0.35, 0.9, f));
  vec3 light = tint * facing * facing * 0.3 + uCool * back * 0.34
             + mix(uAccent, uInk, 0.6) * sheen * (0.42 + 0.4 * uPulse);
  // Deep between the folds: that is where the cloth gets its weight.
  light *= 0.35 + 0.65 * smoothstep(-0.8, 0.35, f);
  gl_FragColor = lay(light, 0.95);
}`,
});
