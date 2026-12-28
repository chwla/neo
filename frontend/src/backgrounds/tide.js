/**
 * Moonlit sea.
 *
 * The horizon sits low, so the water is behind the composer's glass and the sky
 * is behind the conversation. The glitter is the whole picture: a wave only
 * shows the moon when it happens to be tilted the right way, so what is drawn is
 * noise raised until only its crests survive, inside a path that widens as it
 * comes towards you.
 */

import { shaderBackground } from "./shader.js";

export default shaderBackground({
  id: "tide",
  resolution: 0.75,
  warm: 24,
  cool: -36,
  start: 20,
  fragment: `
const float HORIZON = -0.16;
void main() {
  vec2 p = (gl_FragCoord.xy - 0.5 * uSize) / uSize.y;
  float wide = uSize.x / uSize.y;
  vec2 moon = vec2(min(0.44, wide * 0.27), 0.245);
  vec3 pale = mix(uAccent, uInk, 0.72);
  vec3 light = vec3(0.0);
  if (p.y > HORIZON) {
    float d = length(p - moon);
    float disc = smoothstep(0.079, 0.075, d);
    float seas = fbm((p - moon) * 21.0 + 4.0);
    float cloud = fbm(vec2(p.x * 1.5 - uTime * 0.012, p.y * 5.2 + uTime * 0.004) + uSeed);
    float bank = smoothstep(0.46, 0.8, cloud);
    light += pale * disc * (1.05 - 0.5 * seas) * (1.0 - 0.45 * bank);
    light += mix(uAccent, pale, 0.4) * (0.34 * exp(-d * 9.0) + 0.17 * exp(-d * 2.6)) * (1.0 + 0.4 * uPulse);
    light += mix(uCool, uAccent, 0.5) * bank * (0.10 + 0.5 * exp(-d * 3.4)) * smoothstep(HORIZON, HORIZON + 0.16, p.y);
    light += pale * stars(p, 30.0, 0.07) * 0.5 * (1.0 - bank) * smoothstep(0.0, 0.3, p.y) * (1.0 - disc);
    light += uAccent * 0.16 * exp(-(p.y - HORIZON) * 17.0);
  } else {
    float depth = 0.055 / (HORIZON - p.y + 0.012);
    vec2 sea = vec2(p.x * depth * 7.0, depth * 9.0);
    float swell = noise(sea * vec2(0.55, 1.2) + vec2(uTime * 0.12, uTime * 0.55));
    float chop = noise(sea * vec2(2.3, 5.0) + vec2(-uTime * 0.35, uTime * 1.25) + swell * 2.0);
    float fine = noise(sea * vec2(6.1, 11.0) + vec2(uTime * 0.6, -uTime * 1.6));
    float crest = chop * 0.62 + fine * 0.38;
    float near = clamp((HORIZON - p.y) / 0.34, 0.0, 1.0);
    float off = abs(p.x - moon.x + (swell - 0.5) * 0.07) / (0.045 + near * 0.2);
    float path = exp(-off * off);
    float glint = smoothstep(0.6 - 0.1 * path, 0.82, crest);
    light += pale * glint * path * (1.25 - 0.45 * near) * (1.0 + 0.8 * uPulse);
    light += mix(uCool, uAccent, swell) * (0.05 + 0.13 * swell * crest) * (1.0 - 0.45 * near);
    light += uAccent * glint * 0.13 * (1.0 - path);
    light += uAccent * 0.16 * exp((p.y - HORIZON) * 26.0);
  }
  gl_FragColor = lay(light, 1.0);
}`,
});
