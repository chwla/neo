/**
 * Aurora.
 *
 * Real curtains, seen from the shore of a lake. They are drawn on the map first:
 * a few long folded lines, high above the ground. Each pixel looks along its own
 * line across that map and finds where it meets a curtain, so a fold that comes
 * towards you climbs up the sky and one that leaves sinks to the hills, without
 * anyone placing it there.
 *
 * Looking along a sheet of light goes through more of it than looking across,
 * which is why the folds are what shines. The rays are noise on the map as well,
 * so they are equally fine everywhere and crowd together where a curtain turns
 * away.
 */

import { shaderBackground } from "./shader.js";

export default shaderBackground({
  id: "aurora",
  resolution: 0.55,
  fps: 30,
  warm: 38,
  cool: -62,
  start: 186,
  fragment: `
// How far the eye is tipped up, and where on the map its look begins and how it strides.
const float LENS = 0.80, TILT = 0.34, NEAR = 0.9, FAR = 6.0, STRIDE = 1.09;
// The map: a curtain hangs wherever this passes through zero.
float map(vec2 at) {
  float t = uTime * 0.045;
  at.y -= 0.62 * at.x;
  at.y += 0.70 * sin(at.x * 0.95 + t) + 0.30 * sin(at.x * 1.9 - at.y - t * 1.4 + 2.0);
  at.x += 0.36 * sin(at.y * 1.9 + t * 1.1 + 1.0);
  at.y += 0.09 * sin(at.x * 5.2 + t * 2.0);
  return sin(at.y * 1.3 - 0.4);
}
// One curtain, met at this place on the map. "h" is how far above its hem.
// "along" is how fast the map changes in the direction of the look.
vec3 curtain(vec2 at, float h, vec2 look, float along, float wet) {
  float aside = (map(at + vec2(look.y, -look.x) * 0.02) - map(at)) / 0.02;
  float thick = min(3.0, sqrt(1.0 + aside * aside / (along * along)));
  float lit = 0.2 + 0.8 * smoothstep(0.26, 0.64, noise(at * 0.75 + vec2(uTime * 0.02, uTime * -0.03) + 3.0));
  float wide = noise(at * 3.4 + uTime * 0.06);
  float mid = noise(at * 11.0 - uTime * 0.11);
  float fine = mix(noise(at * 30.0 + uTime * 0.2), 0.5, wet);
  float rays = 0.16 + 1.5 * wide * (0.35 + 0.65 * mid) * (0.65 + 0.55 * fine);
  // Every ray hangs to its own length, and on the water the hem is a blur.
  h += (mid - 0.5) * 0.06;
  float up = max(h, 0.0);
  float body = smoothstep(-0.03 - 0.3 * wet, 0.08 + 0.2 * wet, h)
             * (0.8 * exp(-up * 5.0) + 0.42 * exp(-up * 1.6 / (0.25 + 0.95 * wide)));
  vec3 tint = mix(uAccent, uCool, smoothstep(0.1, 0.95, h));
  tint = mix(mix(uAccent, uInk, 0.35 * rays), tint, smoothstep(0.02, 0.16, h));
  float far = smoothstep(FAR, 3.4, at.y) * smoothstep(NEAR, NEAR + 0.3, at.y);
  return tint * body * rays * thick * lit * far;
}
void main() {
  vec2 p = (gl_FragCoord.xy - 0.5 * uSize) / uSize.y;
  float c = cos(TILT), s = sin(TILT);
  float shore = -LENS * s / c;
  // The lake is the same sky upside down, broken into strokes that widen towards you.
  float below = shore - p.y, wet = step(0.0, below);
  float strokes = 2.6 / (abs(below) + 0.045);
  float ripple = (0.6 * noise(vec2(p.x * 5.0, strokes + uTime * 0.35))
                + 0.4 * noise(vec2(p.x * 16.0 + 7.0, strokes * 2.7 - uTime * 0.6)) - 0.5) * wet;
  vec2 q = vec2(p.x + ripple * 0.012, shore + abs(below) * (1.0 + 1.1 * wet) + ripple * 0.3 * smoothstep(0.0, 0.16, below));
  // Hills between the two, dark against the glow.
  float range = noise(p.x * 2.1 + 11.0);
  float land = (0.004 + 0.075 * range * range + 0.016 * noise(p.x * 8.0) + 0.005 * noise(p.x * 55.0)) * (1.0 - 0.35 * wet);
  float open = smoothstep(land, land + 0.004 + 0.05 * wet, q.y - shore);
  float ahead = LENS * c - q.y * s;
  float u = q.x / ahead, v = max(0.001, (q.y * c + LENS * s) / ahead);
  // Where a curtain turns back, the look meets it twice, closer and closer together
  // until a stride steps over both. Such a pair fades out together before that, or
  // the turn is a staircase. Of three, one is left: the curtain that goes on.
  vec3 light = vec3(0.0), held = vec3(0.0);
  float weight = 0.0, last = 0.0;
  // Much nearer than this the look passes under every hem, and past the end over
  // every top. The start leaves room for the other half of a pair, and every look
  // keeps to the same strides, or neighbours would disagree by a hair.
  float stride = STRIDE + 0.06 * wet, end = min(FAR, 4.2 / v);
  float skipped = floor(log(max(1.0, (0.73 - 0.23 * wet) / (v * NEAR))) / log(stride));
  float z = NEAR * pow(stride, skipped);
  if (open > 0.0 && z < end) {
    float reach = length(vec2(u, 1.0));
    vec2 look = vec2(u, 1.0) / reach;
    float was = map(vec2(u * z, z));
    for (int i = 0; i < 22; i++) {
      float next = z * stride;
      float now = map(vec2(u * next, next));
      if (was * now < 0.0) {
        float met = mix(z, next, was / (was - now));
        float paired = min(weight, smoothstep(0.26, stride - 1.0, (met - last) / z));
        light += held * (weight - paired);
        held = curtain(vec2(u * met, met), v * met - 1.0, look, (now - was) / ((next - z) * reach), wet);
        weight = 1.0 - paired;
        last = met;
      }
      z = next;
      was = now;
      if (z > end) break;
    }
  }
  light = (light + held * weight) * (1.0 + 0.8 * uPulse);
  light += mix(uCool, uAccent, 0.6) * (0.07 * exp(-v * 1.6) + 0.12 * exp(-v * 9.0));
  if (wet < 0.5) {
    float dots = stars(q, 26.0, 0.07) + 0.7 * stars(q + 3.0, 44.0, 0.09);
    light += mix(uAccent, uInk, 0.7) * dots * 0.5 * smoothstep(0.05, 0.4, v);
  }
  light *= open * mix(1.0, 0.55 * exp(-below * 1.2), wet);
  gl_FragColor = lay(light, 1.15);
}`,
});
