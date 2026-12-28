/**
 * Koi pond, seen from above.
 *
 * A fish here is a chain. Only the head is steered; every joint behind it is
 * pulled along at a fixed distance from the one in front, so a turn travels down
 * the body the way it does in water and nothing has to be animated by hand. The
 * swimming stroke is a wave laid over that chain, growing towards the tail.
 *
 * Sending a message drops something in the pond: a ring goes out, and the
 * fish nearest to it turn away and hurry for a moment.
 */

const FISH = 6;
const JOINTS = 14;
const PADS = 4;
const RINGS = 7;

//: Half the body's width at each joint, as a share of its length: blunt at the
//: nose, fullest a third of the way back, thin where the tail begins.
const GIRTH = Float64Array.from({ length: JOINTS }, (_, i) => {
  const u = i / (JOINTS - 1);
  return 0.112 * Math.sin(Math.PI * Math.min(1, 0.13 + u * 0.87)) ** 0.7 * (1 - 0.55 * u) + 0.008;
});

const mix = ([r, g, b], [x, y, z], k) =>
  [Math.round(r + (x - r) * k), Math.round(g + (y - g) * k), Math.round(b + (z - b) * k)];
const turnTo = (from, to) => Math.atan2(Math.sin(to - from), Math.cos(to - from));

function spawnFish(width, height, slot, of) {
  const length = 118 + Math.random() * 78;
  const heading = Math.random() * Math.PI * 2;
  const x = ((slot + Math.random()) / of) * width;
  const y = Math.random() * height;
  const curl = (Math.random() - 0.5) * 0.12;
  const joints = [];
  let [px, py, angle] = [x, y, heading + Math.PI];
  for (let i = 0; i < JOINTS; i += 1) {
    joints.push({ x: px, y: py });
    angle += curl;
    px += Math.cos(angle) * (length / JOINTS);
    py += Math.sin(angle) * (length / JOINTS);
  }
  return {
    length,
    heading,
    joints,
    speed: 20 + Math.random() * 17,
    hurry: 0,
    phase: Math.random() * 6.28,
    goal: null,
    //: Which of the two liveries it wears, and where its patches sit.
    pale: slot % 2 === 0,
    patches: Array.from({ length: 3 }, (_, i) => ({
      from: 1 + i * 4 + Math.floor(Math.random() * 2),
      span: 2 + Math.floor(Math.random() * 2),
      side: Math.random() - 0.5,
    })),
  };
}

function spawnPad(width, height, slot) {
  //: Kept to the edges, one to a corner: pads frame the pond, and the middle
  //: belongs to the conversation.
  const right = slot % 2;
  const low = slot > 1;
  return {
    x: width * (right ? 0.86 + Math.random() * 0.12 : 0.2 + Math.random() * 0.1),
    y: height * (low ? 0.78 + Math.random() * 0.14 : 0.06 + Math.random() * 0.14),
    radius: 40 + Math.random() * 38,
    angle: Math.random() * 6.28,
    phase: Math.random() * 6.28,
  };
}

export default {
  id: "koi",
  bloom: 2,

  create({ width, height, palette, intensity }) {
    let w = width;
    let h = height;
    let colours = palette;
    let tones = null;
    const alpha = intensity.alpha;
    const count = Math.max(3, Math.round(FISH * intensity.density));
    const fish = Array.from({ length: count }, (_, i) => spawnFish(w, h, i, count));
    const pads = Array.from({ length: PADS }, (_, i) => spawnPad(w, h, i));
    const rings = Array.from({ length: RINGS }, () => ({ age: 9, x: 0, y: 0, force: 1 }));
    let nextRing = 1.5;
    const left = new Float64Array(JOINTS * 2);
    const right = new Float64Array(JOINTS * 2);

    function drop(x, y, force) {
      const ring = rings.reduce((oldest, one) => (one.age > oldest.age ? one : oldest));
      Object.assign(ring, { age: 0, x, y, force });
    }

    function tint() {
      const { accent, ink, isLight, rgba } = colours;
      const lift = Math.min(1, (isLight ? 1.25 : 1) * alpha);
      const pale = mix(accent, ink, isLight ? 0.12 : 0.62);
      const deep = mix(accent, ink, isLight ? 0.5 : 0.1);
      tones = {
        body: [rgba(deep, 0.34 * lift), rgba(pale, 0.36 * lift)],
        patch: [rgba(pale, 0.42 * lift), rgba(accent, 0.62 * lift)],
        fin: rgba(mix(accent, ink, 0.3), 0.19 * lift),
        rib: rgba(mix(accent, ink, 0.4), 0.2 * lift),
        eye: rgba(isLight ? ink : colours.bg, 0.7 * lift),
        pad: rgba(accent, 0.075 * lift),
        vein: rgba(accent, 0.15 * lift),
        ring: accent,
        ringAlpha: 0.5 * lift,
      };
    }

    function steer(one, dt) {
      const head = one.joints[0];
      const goal = one.goal;
      if (!goal || goal.wait <= 0 || Math.hypot(goal.x - head.x, goal.y - head.y) < 60) {
        //: Past the edges on purpose, so they come and go rather than circling
        //: a tank.
        one.goal = {
          x: (Math.random() * 1.24 - 0.12) * w,
          y: (Math.random() * 1.24 - 0.12) * h,
          wait: 9 + Math.random() * 8,
        };
      }
      one.goal.wait -= dt;
      let want = Math.atan2(one.goal.y - head.y, one.goal.x - head.x);
      for (const ring of rings) {
        if (ring.age > 1.1 || ring.force < 1) continue;
        const [dx, dy] = [head.x - ring.x, head.y - ring.y];
        if (Math.hypot(dx, dy) < 420) {
          want = Math.atan2(dy, dx);
          one.hurry = Math.max(one.hurry, 1.1 - ring.age);
        }
      }
      one.hurry *= Math.exp(-dt * 1.1);
      const agile = 0.55 + one.hurry * 2.6;
      one.heading += Math.max(-agile * dt, Math.min(agile * dt, turnTo(one.heading, want)));
      //: Stroke and glide: the push comes with the beat of the tail.
      const beat = 2.6 + one.hurry * 7;
      one.phase += dt * beat;
      const pace = one.speed * (0.72 + 0.4 * Math.sin(one.phase * 0.5) ** 2) * (1 + one.hurry * 4.2);
      head.x += Math.cos(one.heading) * pace * dt;
      head.y += Math.sin(one.heading) * pace * dt;
      const gap = one.length / JOINTS;
      for (let i = 1; i < JOINTS; i += 1) {
        const [ahead, joint] = [one.joints[i - 1], one.joints[i]];
        const away = Math.atan2(joint.y - ahead.y, joint.x - ahead.x);
        joint.x = ahead.x + Math.cos(away) * gap;
        joint.y = ahead.y + Math.sin(away) * gap;
      }
    }

    //: Both flanks of the fish, with the stroke laid over the chain.
    function shape(one) {
      const swing = one.length * (0.05 + one.hurry * 0.03);
      for (let i = 0; i < JOINTS; i += 1) {
        const a = one.joints[Math.max(0, i - 1)];
        const b = one.joints[Math.min(JOINTS - 1, i + 1)];
        const long = Math.hypot(a.x - b.x, a.y - b.y) || 1;
        const [nx, ny] = [-(a.y - b.y) / long, (a.x - b.x) / long];
        const u = i / (JOINTS - 1);
        const sway = Math.sin(one.phase - u * 3.6) * swing * (0.12 + u * u);
        const half = GIRTH[i] * one.length;
        const { x, y } = one.joints[i];
        left[i * 2] = x + nx * (sway + half);
        left[i * 2 + 1] = y + ny * (sway + half);
        right[i * 2] = x + nx * (sway - half);
        right[i * 2 + 1] = y + ny * (sway - half);
      }
    }

    //: A smooth line through one flank, from joint `from` to joint `to`.
    function trace(ctx, side, from, to) {
      const step = from < to ? 1 : -1;
      for (let i = from; i !== to; i += step) {
        const n = i + step;
        ctx.quadraticCurveTo(side[i * 2], side[i * 2 + 1],
          (side[i * 2] + side[n * 2]) / 2, (side[i * 2 + 1] + side[n * 2 + 1]) / 2);
      }
      ctx.lineTo(side[to * 2], side[to * 2 + 1]);
    }

    function fin(ctx, x, y, angle, long, wide) {
      const [cx, cy] = [Math.cos(angle), Math.sin(angle)];
      ctx.beginPath();
      ctx.moveTo(x, y);
      ctx.quadraticCurveTo(x + cx * long * 0.55 - cy * wide, y + cy * long * 0.55 + cx * wide, x + cx * long, y + cy * long);
      ctx.quadraticCurveTo(x + cx * long * 0.62 + cy * wide * 0.7, y + cy * long * 0.62 - cx * wide * 0.7, x, y);
      ctx.fill();
    }

    function draw(ctx, one) {
      const head = one.joints[0];
      const reach = one.length * 1.5;
      if (head.x < -reach || head.x > w + reach || head.y < -reach || head.y > h + reach) return;
      shape(one);
      const last = JOINTS - 1;
      const size = one.length;
      const livery = one.pale ? 1 : 0;
      const beat = Math.sin(one.phase);

      //: Fins under the body. They sweep back when it hurries.
      ctx.fillStyle = tones.fin;
      const back = one.heading + Math.PI;
      const open = 0.95 - Math.min(0.55, one.hurry * 0.5) + beat * 0.12;
      fin(ctx, left[6], left[7], back - open, size * 0.31, size * 0.11);
      fin(ctx, right[6], right[7], back + open, size * 0.31, -size * 0.11);
      fin(ctx, left[16], left[17], back - open * 0.6, size * 0.14, size * 0.04);
      fin(ctx, right[16], right[17], back + open * 0.6, size * 0.14, -size * 0.04);
      const [tx, ty] = [(left[last * 2] + right[last * 2]) / 2, (left[last * 2 + 1] + right[last * 2 + 1]) / 2];
      const [bx, by] = [(left[last * 2 - 4] + right[last * 2 - 4]) / 2, (left[last * 2 - 3] + right[last * 2 - 3]) / 2];
      const tail = Math.atan2(ty - by, tx - bx) + Math.sin(one.phase - 4.4) * 0.34;
      fin(ctx, tx, ty, tail - 0.36, size * 0.46, size * 0.1);
      fin(ctx, tx, ty, tail + 0.36, size * 0.46, -size * 0.1);
      fin(ctx, tx, ty, tail, size * 0.34, size * 0.06);

      //: The nose is a curve past the first joint; the joints alone would cut
      //: the head off square.
      const [nx, ny] = [Math.cos(one.heading) * size * 0.075, Math.sin(one.heading) * size * 0.075];
      ctx.beginPath();
      ctx.moveTo(right[0], right[1]);
      ctx.bezierCurveTo(right[0] + nx, right[1] + ny, left[0] + nx, left[1] + ny, left[0], left[1]);
      trace(ctx, left, 0, last);
      ctx.lineTo(right[last * 2], right[last * 2 + 1]);
      trace(ctx, right, last, 0);
      ctx.closePath();
      ctx.fillStyle = tones.body[livery];
      ctx.fill();

      ctx.fillStyle = tones.patch[livery];
      for (const { from, span, side } of one.patches) {
        const i = Math.min(last - 1, from);
        const k = 0.5 + side * 0.7;
        const at = (n, share) => [
          left[n * 2] + (right[n * 2] - left[n * 2]) * share,
          left[n * 2 + 1] + (right[n * 2 + 1] - left[n * 2 + 1]) * share,
        ];
        const j = Math.min(last, i + span);
        const middle = Math.round((i + j) / 2);
        const [ax, ay] = at(i, k);
        const [zx, zy] = at(j, k);
        const [lx, ly] = at(middle, Math.max(0.04, k - 0.72));
        const [rx, ry] = at(middle, Math.min(0.96, k + 0.72));
        ctx.beginPath();
        ctx.moveTo(ax, ay);
        ctx.quadraticCurveTo(lx, ly, zx, zy);
        ctx.quadraticCurveTo(rx, ry, ax, ay);
        ctx.fill();
      }

      ctx.strokeStyle = tones.rib;
      ctx.lineWidth = Math.max(0.8, size * 0.011);
      ctx.beginPath();
      //: Whiskers, trailing back from the corners of the mouth.
      for (const [side, out] of [[left, 1], [right, -1]]) {
        const [mx, my] = [side[0] + nx * 0.5, side[1] + ny * 0.5];
        ctx.moveTo(mx, my);
        ctx.quadraticCurveTo(mx - ny * out * 0.6, my + nx * out * 0.6,
          mx - ny * out * 0.8 - nx * 0.75, my + nx * out * 0.8 - ny * 0.75);
      }
      ctx.moveTo((left[8] + right[8]) / 2, (left[9] + right[9]) / 2);
      for (let i = 5; i < last - 1; i += 1) {
        ctx.lineTo((left[i * 2] + right[i * 2]) / 2, (left[i * 2 + 1] + right[i * 2 + 1]) / 2);
      }
      ctx.stroke();

      ctx.fillStyle = tones.eye;
      for (const share of [0.16, 0.84]) {
        ctx.beginPath();
        ctx.arc(left[2] + (right[2] - left[2]) * share, left[3] + (right[3] - left[3]) * share, size * 0.013, 0, 6.29);
        ctx.fill();
      }
    }

    function drawPad(ctx, pad, t) {
      const turn = pad.angle + Math.sin(t * 0.07 + pad.phase) * 0.14;
      const x = pad.x + Math.sin(t * 0.11 + pad.phase) * 5;
      const y = pad.y + Math.cos(t * 0.09 + pad.phase) * 4;
      ctx.beginPath();
      ctx.moveTo(x, y);
      ctx.arc(x, y, pad.radius, turn + 0.2, turn + 6.08);
      ctx.closePath();
      ctx.fillStyle = tones.pad;
      ctx.fill();
      ctx.strokeStyle = tones.vein;
      ctx.lineWidth = 1;
      ctx.stroke();
      ctx.beginPath();
      for (let i = 1; i < 9; i += 1) {
        const a = turn + 0.2 + (i / 9) * 5.88;
        ctx.moveTo(x + Math.cos(a) * pad.radius * 0.14, y + Math.sin(a) * pad.radius * 0.14);
        ctx.lineTo(x + Math.cos(a) * pad.radius * 0.84, y + Math.sin(a) * pad.radius * 0.84);
      }
      ctx.stroke();
    }

    return {
      resize(nextWidth, nextHeight) {
        const scaleX = nextWidth / (w || nextWidth);
        const scaleY = nextHeight / (h || nextHeight);
        for (const one of fish) {
          const [dx, dy] = [one.joints[0].x * (scaleX - 1), one.joints[0].y * (scaleY - 1)];
          for (const joint of one.joints) {
            joint.x += dx;
            joint.y += dy;
          }
          one.goal = null;
        }
        for (const pad of pads) {
          pad.x *= scaleX;
          pad.y *= scaleY;
        }
        w = nextWidth;
        h = nextHeight;
      },
      retint(next) {
        colours = next;
        tones = null;
      },
      pulse() { drop(w * (0.35 + Math.random() * 0.3), h * 0.82, 1); },
      frame(ctx, dt, t) {
        if (!tones) tint();
        nextRing -= dt;
        if (nextRing <= 0) {
          nextRing = 2.6 + Math.random() * 4;
          drop(Math.random() * w, Math.random() * h, 0.5);
        }
        ctx.lineJoin = "round";
        for (const ring of rings) {
          ring.age += dt;
          const life = 3.4 * (0.6 + ring.force * 0.6);
          if (ring.age >= life) continue;
          const fade = (1 - ring.age / life) ** 2;
          for (let i = 0; i < 3; i += 1) {
            const radius = (ring.age - i * 0.28) * 74 * ring.force + 2;
            if (radius <= 2) continue;
            ctx.beginPath();
            ctx.ellipse(ring.x, ring.y, radius, radius * 0.94, 0, 0, 6.29);
            ctx.strokeStyle = colours.rgba(tones.ring, tones.ringAlpha * fade * (1 - i * 0.28));
            ctx.lineWidth = 1.5 - i * 0.35;
            ctx.stroke();
          }
        }
        for (const one of fish) {
          if (dt) steer(one, dt);
          draw(ctx, one);
        }
        //: Pads last. They float, and a fish going under one is most of what
        //: says this is water.
        for (const pad of pads) drawPad(ctx, pad, t);
      },
    };
  },
};
