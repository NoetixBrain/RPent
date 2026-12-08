const REPLAY_LEVELS = [0.015, 0.023, 0.11, 0.38, 0.57, 0.52, 0.76, 0.72, 0.88, 0.85, 0.96, 0.992];

export function simulatedProgress(elapsed, duration) {
  const points = [];
  function scoreAt(time) {
    const position = Math.min(1, time / duration) * (REPLAY_LEVELS.length - 1);
    const index = Math.floor(position);
    const start = REPLAY_LEVELS[index];
    const end = REPLAY_LEVELS[index + 1] ?? start;
    return start + (end - start) * (position - index);
  }
  for (let time = 0; time < elapsed; time += 0.5) points.push([time, scoreAt(time)]);
  points.push([elapsed, scoreAt(elapsed)]);
  return points;
}

export function createProgressPlot(canvas) {
  const ctx = canvas.getContext("2d");
  let points = [];
  let duration = 0;

  function draw() {
    const { width, height } = canvas.getBoundingClientRect();
    if (width < 80 || height < 45) return;
    const density = Math.min(window.devicePixelRatio || 1, 2);
    const pixelWidth = Math.round(width * density);
    const pixelHeight = Math.round(height * density);
    if (canvas.width !== pixelWidth) canvas.width = pixelWidth;
    if (canvas.height !== pixelHeight) canvas.height = pixelHeight;
    ctx.setTransform(density, 0, 0, density, 0, 0);
    ctx.clearRect(0, 0, width, height);

    const left = 29;
    const right = width - 24;
    const top = 9;
    const bottom = height - 21;
    const x = (time) => left + time / (duration || 1) * (right - left);
    const y = (score) => bottom - score * (bottom - top);
    ctx.font = "10px ui-monospace, monospace";
    ctx.fillStyle = "#5a6f77";
    ctx.strokeStyle = "#dfe9e8";
    ctx.textBaseline = "middle";
    ctx.textAlign = "right";
    for (const score of [0, 0.5, 1]) {
      ctx.beginPath();
      ctx.moveTo(left, y(score));
      ctx.lineTo(right, y(score));
      ctx.stroke();
      ctx.fillText(score.toFixed(1), left - 6, y(score));
    }
    ctx.textAlign = "center";
    for (let tick = 0; tick <= 4; tick++) {
      const mark = left + tick / 4 * (right - left);
      ctx.beginPath();
      ctx.moveTo(mark, top);
      ctx.lineTo(mark, bottom);
      ctx.stroke();
      if (duration) {
        const time = duration * tick / 4;
        ctx.fillText(time.toFixed(duration < 8 ? 1 : 0) + "s", mark, bottom + 12);
      }
    }
    if (!points.length) return;

    const [firstTime, firstScore] = points[0];
    const [lastTime, lastScore] = points.at(-1);
    const line = new Path2D();
    line.moveTo(x(firstTime), y(firstScore));
    let previousScore = firstScore;
    for (const [time, score] of points.slice(1)) {
      line.lineTo(x(time), y(previousScore));
      line.lineTo(x(time), y(score));
      previousScore = score;
    }
    const area = new Path2D(line);
    area.lineTo(x(lastTime), bottom);
    area.lineTo(x(firstTime), bottom);
    area.closePath();
    const fill = ctx.createLinearGradient(0, top, 0, bottom);
    fill.addColorStop(0, "rgba(6, 137, 115, .17)");
    fill.addColorStop(1, "rgba(6, 137, 115, .015)");
    ctx.fillStyle = fill;
    ctx.fill(area);

    ctx.strokeStyle = "#0d7969";
    ctx.lineWidth = 2;
    ctx.lineJoin = "round";
    ctx.stroke(line);
    ctx.setLineDash([3, 3]);
    ctx.strokeStyle = "#577d78";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(x(lastTime), top);
    ctx.lineTo(x(lastTime), bottom);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.beginPath();
    ctx.arc(x(lastTime), y(lastScore), 3.7, 0, Math.PI * 2);
    ctx.fillStyle = "#0d7969";
    ctx.fill();
    ctx.strokeStyle = "#fff";
    ctx.stroke();
  }

  new ResizeObserver(draw).observe(canvas);
  return (series, seconds) => {
    points = series;
    duration = seconds;
    draw();
  };
}
