/**
 * Galaxy.
 *
 * A few thousand stars placed once, on the arms of a spiral, and turned as one
 * by the graphics card. The pattern turns rigidly on purpose: stars nearer the
 * middle really do orbit faster, and drawing that winds the arms up until there
 * are none.
 *
 * The haze underneath is the expensive half and the one that hardly moves, so it
 * is painted into a small texture a few times a second and stretched over the
 * field on every frame. The stars on top are what the eye follows, and they are
 * drawn sharp each time.
 *
 * Sending a message sends a ring of light out through the arms.
 */

import { colourFamily, createCover, createProgram, setUniforms } from "./shader.js";

const STARS = 15000;
//: Scattered over the whole window, belonging to no arm.
const FAR = 420;
//: The haze is this share of the field's size, and this many seconds old at most.
const HAZE_SCALE = 0.34;
const HAZE_AGE = 0.12;

const HAZE_VERTEX = `
attribute vec2 aAt;
void main() { gl_Position = vec4(aAt, 0.0, 1.0); }`;

//: Shared by both programs, so the haze and the stars are the same disc.
const PLACE = `
const float LEAN = 1.05, ROLL = -0.42, SPREAD = 0.8;
vec2 middle(vec2 size) { return vec2(min(0.2, size.x / size.y * 0.12), 0.05); }`;

const HAZE = `${PLACE}
void main() {
  vec2 p = (gl_FragCoord.xy - 0.5 * uSize) / uSize.y;
  vec2 q = p - middle(uSize);
  float c = cos(ROLL), s = sin(ROLL);
  q = vec2(q.x * c + q.y * s, -q.x * s + q.y * c);
  vec2 flat2 = vec2(q.x, q.y / cos(LEAN)) / SPREAD;
  float r = length(flat2);
  float a = atan(flat2.y, flat2.x) + uTime * 0.03;
  float arm = 0.5 + 0.5 * cos(2.0 * (a - log(r + 0.06) * 2.5));
  float dust = fbm(flat2 * 5.0 + vec2(uTime * 0.01, uSeed));
  float core = exp(-dot(q, q * vec2(1.0, 2.6)) * 95.0);
  float bulge = exp(-length(q * vec2(1.0, 1.75)) * 10.5);
  float haze = (0.12 + 0.88 * arm * arm) * exp(-r * 2.1) * smoothstep(0.18, 0.8, dust) * smoothstep(0.02, 0.22, r);
  // Lanes of dust on the inside edge of each arm, where the haze is swallowed.
  float lane = 0.5 + 0.5 * cos(2.0 * (a - log(r + 0.06) * 2.5) + 1.1);
  haze *= 1.0 - 0.7 * smoothstep(0.7, 1.0, lane) * smoothstep(0.35, 0.65, fbm(flat2 * 9.0 + 3.0));
  vec3 light = mix(uAccent, uCool, smoothstep(0.1, 0.8, r)) * haze * 1.75
             + mix(uWarm, uInk, 0.55) * core * (0.95 + 0.5 * uPulse)
             + mix(uAccent, uWarm, 0.5) * bulge * 0.62;
  gl_FragColor = lay(light, 1.0);
}`;

const STRETCH = `
uniform sampler2D uHaze;
void main() {
  gl_FragColor = texture2D(uHaze, gl_FragCoord.xy / uSize);
}`;

const STAR_VERTEX = `
#ifdef GL_FRAGMENT_PRECISION_HIGH
precision highp float;
#else
precision mediump float;
#endif
attribute vec4 aStar;
uniform vec2 uSize;
uniform float uTime, uPulse, uScale;
varying vec3 vStar;
${PLACE}
void main() {
  float r = aStar.x, h = aStar.w;
  if (r < 0.0) {
    // A far star: its place is already a place on the screen.
    gl_Position = vec4(aStar.yz, 0.0, 1.0);
    vStar = vec3(0.3, h, (0.25 + 0.5 * h) * (0.65 + 0.35 * sin(uTime * (0.4 + h) + h * 70.0)));
    gl_PointSize = uScale * (1.4 + 1.6 * h * h);
    return;
  }
  float a = aStar.y - uTime * 0.03;
  vec3 at = vec3(cos(a) * r, sin(a) * r, aStar.z);
  float c = cos(LEAN), s = sin(LEAN);
  vec2 q = vec2(at.x, at.y * c + at.z * s);
  float near = 1.0 / (1.0 + (at.y * s - at.z * c) * 0.22);
  q *= SPREAD * near;
  c = cos(ROLL); s = sin(ROLL);
  q = vec2(q.x * c - q.y * s, q.x * s + q.y * c) + middle(uSize);
  gl_Position = vec4(q * 2.0 * vec2(uSize.y / uSize.x, 1.0), 0.0, 1.0);
  float ring = uPulse > 0.02 ? exp(-pow((r + log(uPulse) * 0.62) * 9.0, 2.0)) * uPulse : 0.0;
  float twinkle = 0.7 + 0.3 * sin(uTime * (0.5 + h * 2.0) + h * 90.0);
  vStar = vec3(r, h, (0.34 + 0.9 * pow(h, 5.0)) * twinkle * (1.0 + 5.0 * ring));
  gl_PointSize = uScale * near * (1.7 + 3.8 * pow(h, 11.0) + 1.6 * ring);
}`;

const STAR = `
varying vec3 vStar;
void main() {
  float d = length(gl_PointCoord - 0.5) * 2.0;
  float body = smoothstep(1.0, 0.0, d);
  vec3 tint = mix(mix(uWarm, uInk, 0.5), mix(uAccent, uInk, 0.18), smoothstep(0.04, 0.32, vStar.x));
  tint = mix(tint, uCool, smoothstep(0.35, 1.0, vStar.x) * 0.75);
  tint = mix(tint, uInk, step(0.93, vStar.y) * 0.6);
  gl_FragColor = lay(tint * body * vStar.z, 0.85);
}`;

/** One bell curve's worth of spread, near enough, out of three flat draws. */
const spread = () => (Math.random() + Math.random() + Math.random()) / 1.5 - 1;

function placeStars(count) {
  const data = new Float32Array((count + FAR) * 4);
  for (let i = count; i < count + FAR; i += 1) {
    data.set([-1, Math.random() * 2 - 1, Math.random() * 2 - 1, Math.random()], i * 4);
  }
  for (let i = 0; i < count; i += 1) {
    const bulge = Math.random() < 0.2;
    const r = bulge ? Math.abs(spread()) * 0.2 : 0.07 + Math.random() ** 1.35 * 1.05;
    const arm = Math.floor(Math.random() * 2) * Math.PI;
    //: A quarter of the disc ignores the arms. Without them the gaps between
    //: the arms are empty and it reads as a drawing of a spiral.
    const loose = bulge || Math.random() < 0.3;
    const angle = loose ? Math.random() * Math.PI * 2
      : arm + Math.log(r + 0.06) * 2.5 + spread() * (0.42 + 0.26 / (r + 0.4));
    data.set([r, angle, spread() * (bulge ? 0.09 : 0.022), Math.random()], i * 4);
  }
  return data;
}

export default {
  id: "galaxy",
  surface: "webgl",
  //: Points a pixel or two wide are the one thing here that a stretched
  //: canvas would smear.
  resolution: 1,
  fps: 60,

  create({ gl, palette, intensity, dpr }) {
    const haze = createProgram(gl, HAZE_VERTEX, HAZE);
    const star = createProgram(gl, STAR_VERTEX, STAR);
    const stretch = createProgram(gl, HAZE_VERTEX, STRETCH);
    const cover = createCover(gl);
    const texture = gl.createTexture();
    const target = gl.createFramebuffer();
    let hazeWidth = 0;
    let hazeHeight = 0;
    let hazeAge = Infinity;
    const count = Math.round(STARS * intensity.density);
    const buffer = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
    gl.bufferData(gl.ARRAY_BUFFER, placeStars(count), gl.STATIC_DRAW);
    const seed = Math.random() * 100;
    let colours = colourFamily(palette, 36, -52);
    let light = palette.isLight ? 1 : 0;
    let pulse = 0;
    //: Stars add up, and in the bulge there are hundreds to a spot. With words in
    //: front the brightest of them counts instead, so none gets past the lid.
    const brightest = gl.getExtension("EXT_blend_minmax");
    const settled = (check) => [haze, star, stretch].every((program) => check(program.status()));

    function paintHaze(values) {
      const nextWidth = Math.max(1, Math.round(gl.drawingBufferWidth * HAZE_SCALE));
      const nextHeight = Math.max(1, Math.round(gl.drawingBufferHeight * HAZE_SCALE));
      gl.bindTexture(gl.TEXTURE_2D, texture);
      if (nextWidth !== hazeWidth || nextHeight !== hazeHeight) {
        [hazeWidth, hazeHeight] = [nextWidth, nextHeight];
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, hazeWidth, hazeHeight, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
        //: Sizes that are not powers of two need both of these in WebGL 1.
        for (const side of [gl.TEXTURE_WRAP_S, gl.TEXTURE_WRAP_T]) gl.texParameteri(gl.TEXTURE_2D, side, gl.CLAMP_TO_EDGE);
        for (const filter of [gl.TEXTURE_MIN_FILTER, gl.TEXTURE_MAG_FILTER]) gl.texParameteri(gl.TEXTURE_2D, filter, gl.LINEAR);
      }
      gl.bindFramebuffer(gl.FRAMEBUFFER, target);
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, texture, 0);
      gl.viewport(0, 0, hazeWidth, hazeHeight);
      gl.useProgram(haze.program);
      setUniforms(gl, haze, { ...values, uSize: [hazeWidth, hazeHeight] });
      cover.draw(haze);
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      gl.viewport(0, 0, gl.drawingBufferWidth, gl.drawingBufferHeight);
    }


    return {
      ready: () => settled((status) => status !== "pending"),
      failed: () => [haze, star, stretch].some((program) => program.status() === "failed"),
      resize() { hazeAge = Infinity; },
      retint(next) {
        hazeAge = Infinity;
        colours = colourFamily(next, 36, -52);
        light = next.isLight ? 1 : 0;
      },
      pulse() { pulse = 1; },
      frame(_, dt, t) {
        if (!settled((status) => status === "ready")) return;
        pulse *= Math.exp(-dt * 1.1);
        const values = {
          ...colours,
          uSize: [gl.drawingBufferWidth, gl.drawingBufferHeight],
          uTime: t,
          uGain: intensity.alpha,
          uDense: intensity.density,
          uLight: light,
          uPulse: pulse,
          uSeed: seed,
          uScale: dpr ? dpr() : 1,
        };
        //: The flash of a sent message is the one thing in the haze that is quick.
        hazeAge += dt;
        if (hazeAge >= HAZE_AGE || pulse > 0.05 || !dt) {
          paintHaze(values);
          hazeAge = 0;
        }
        gl.useProgram(stretch.program);
        gl.bindTexture(gl.TEXTURE_2D, texture);
        setUniforms(gl, stretch, values);
        cover.draw(stretch);

        gl.useProgram(star.program);
        setUniforms(gl, star, values);
        gl.enable(gl.BLEND);
        gl.blendFunc(gl.ONE, light ? gl.ONE_MINUS_SRC_ALPHA : gl.ONE);
        if (colours.uCalm && brightest) gl.blendEquation(brightest.MAX_EXT);
        const at = gl.getAttribLocation(star.program, "aStar");
        gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
        gl.enableVertexAttribArray(at);
        gl.vertexAttribPointer(at, 4, gl.FLOAT, false, 0, 0);
        //: Without that way of blending only the far ones are left, over the haze.
        const from = colours.uCalm && !brightest ? count : 0;
        gl.drawArrays(gl.POINTS, from, count + FAR - from);
        gl.blendEquation(gl.FUNC_ADD);
        gl.disable(gl.BLEND);
      },
      destroy() {
        gl.deleteBuffer(buffer);
        gl.deleteTexture(texture);
        gl.deleteFramebuffer(target);
        stretch.destroy();
        cover.destroy();
        haze.destroy();
        star.destroy();
      },
    };
  },
};
