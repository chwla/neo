/**
 * Black hole.
 *
 * Light really is bent here. Each pixel sends a ray past the hole and pulls it
 * inward as it goes, so the far side of the disc is lifted over the top and
 * under the bottom of the shadow without anyone drawing it there. The disc is
 * brighter on the side turning towards you, for the same reason a siren is
 * higher when it approaches.
 *
 * It hangs to the upper right, where the transcript is not.
 */

import { shaderBackground } from "./shader.js";

export default shaderBackground({
  id: "blackhole",
  resolution: 0.55,
  warm: 26,
  cool: -34,
  start: 12,
  fragment: `
const float INNER = 2.7, OUTER = 9.5;
// Colour, and in the fourth place how much of what lies behind it is hidden.
vec4 disc(vec3 at, vec3 dir) {
  float r = length(at.xz);
  float a = atan(at.z, at.x);
  // Two blends of the same texture, half a cycle apart, so shearing never
  // winds it up into rings.
  float grain = 0.0;
  for (int i = 0; i < 2; i++) {
    float phase = fract(uTime * 0.035 + float(i) * 0.5);
    float weight = 1.0 - abs(phase * 2.0 - 1.0);
    float b = a + 26.0 * phase / pow(r, 1.5) * 3.0 + float(i) * 2.4;
    vec2 q = vec2(cos(b), sin(b)) * (1.6 + r * 0.22);
    grain += weight * fbm(vec2(r * 2.6 + q.x, q.y * 1.7) + float(i) * 9.0 + uSeed);
  }
  float band = smoothstep(INNER, INNER + 0.5, r) * smoothstep(OUTER, INNER + 1.8, r);
  float heat = pow(INNER / r, 1.35);
  vec3 way = normalize(vec3(-at.z, 0.0, at.x));
  float boost = pow(1.0 / (1.0 + 0.5 * dot(way, dir) / sqrt(r * 0.42)), 3.2);
  vec3 tint = mix(uCool, uAccent, smoothstep(0.12, 0.5, heat));
  tint = mix(tint, mix(uWarm, uInk, 0.72), smoothstep(0.5, 1.0, heat));
  float glow = band * (0.22 + 1.5 * grain * grain) * (0.35 + 1.9 * heat);
  return vec4(tint * glow * boost * (1.0 + 1.1 * uPulse), min(0.6, band * (0.15 + 0.8 * heat)));
}
void main() {
  float wide = uSize.x / uSize.y;
  vec2 p = (gl_FragCoord.xy - 0.5 * uSize) / uSize.y;
  vec2 centre = vec2(min(0.36, wide * 0.22), 0.15);
  float tilt = -0.32;
  vec2 q = mat2(cos(tilt), -sin(tilt), sin(tilt), cos(tilt)) * (p - centre);
  vec3 eye = vec3(0.0, 2.35 + 0.35 * sin(uTime * 0.05), -21.0);
  vec3 ahead = normalize(-eye);
  vec3 side = normalize(cross(vec3(0.0, 1.0, 0.0), ahead));
  vec3 dir = normalize(ahead * 1.65 + side * q.x + cross(ahead, side) * q.y);
  vec3 at = eye;
  vec3 light = vec3(0.0);
  float shadow = 0.0;
  float veil = 1.0;
  vec3 spun = cross(at, dir);
  float twist = dot(spun, spun);
  // A ray that never comes near the disc is plain sky, and most of them are.
  if (twist < 170.0) {
    at += dir * 8.5;
    for (int i = 0; i < 72; i++) {
      float r2 = dot(at, at);
      if (r2 < 1.05) { shadow = 1.0; break; }
      if (r2 > 240.0 && dot(at, dir) > 0.0) break;
      float r = sqrt(r2);
      float stride = clamp(r * 0.13, 0.07, 1.1);
      dir += -1.5 * twist * at / (r2 * r2 * r) * stride;
      vec3 next = at + dir * stride;
      if (at.y * next.y < 0.0) {
        vec3 hit = mix(at, next, at.y / (at.y - next.y));
        float far = length(hit.xz);
        if (far > INNER && far < OUTER) {
          vec4 part = disc(hit, normalize(dir));
          light += part.rgb * veil;
          veil *= 1.0 - part.a;
        }
      }
      at = next;
    }
  }
  dir = normalize(dir);
  vec2 sky = vec2(atan(dir.x, dir.z), dir.y) * 1.4;
  float dots = stars(sky * 1.0, 24.0, 0.08) + 0.6 * stars(sky + 5.0, 46.0, 0.1);
  light += mix(uAccent, uInk, 0.75) * dots * 0.6 * veil * (1.0 - shadow);
  light += uAccent * 0.05 * exp(-dot(q, q) * 9.0);
  vec4 out4 = lay(light, 0.9);
  // The shadow is the one thing here that is darker than the page.
  float dark = shadow * veil * (uLight > 0.5 ? 0.8 : 0.75);
  out4 = vec4(out4.rgb + uAccent * uPigment * uLight * 0.45 * dark * (1.0 - out4.a), max(out4.a, dark));
  // On paper the hole itself is the darkest thing there is, and it is not light.
  gl_FragColor = uLight > 0.5 ? behindWords(out4) : out4;
}`,
});
