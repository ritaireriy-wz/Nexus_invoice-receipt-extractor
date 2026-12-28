"use strict";

const figures = JSON.parse(document.getElementById("figures").textContent);
const styles = getComputedStyle(document.documentElement);
const colour = (name) => styles.getPropertyValue(name).trim();
const exact = new Intl.NumberFormat("en-KE", { minimumFractionDigits: 2 });
const short = new Intl.NumberFormat("en", { notation: "compact", maximumFractionDigits: 1 });
const month = new Intl.DateTimeFormat("en-GB", { month: "short" });

Chart.defaults.font.family = '"Hanken Grotesk", system-ui, sans-serif';
Chart.defaults.font.size = 13;
Chart.defaults.color = colour("--muted");
if (matchMedia("(prefers-reduced-motion: reduce)").matches) Chart.defaults.animation = false;

/** Writes each amount beside its bar, so nobody has to hover to read it. */
const amounts = {
  id: "amounts",
  afterDatasetsDraw(chart) {
    const { ctx } = chart;
    const across = chart.options.indexAxis === "y";
    ctx.save();
    ctx.fillStyle = colour("--ink");
    ctx.font = `600 12px ${Chart.defaults.font.family}`;
    chart.getDatasetMeta(0).data.forEach((bar, index) => {
      const value = chart.data.datasets[0].data[index];
      if (!value) return;
      ctx.textAlign = across ? "left" : "center";
      ctx.textBaseline = across ? "middle" : "bottom";
      const x = across ? Math.max(bar.x, bar.base) + 6 : bar.x;
      const y = across ? bar.y : Math.min(bar.y, bar.base) - 5;
      ctx.fillText(short.format(value), x, y);
    });
    ctx.restore();
  },
};

function wrap(text) {
  const lines = [""];
  for (const word of text.split(" ")) {
    if ((lines.at(-1) + word).length > 18) lines.push("");
    lines[lines.length - 1] = `${lines.at(-1)} ${word}`.trim();
  }
  return lines.filter(Boolean);
}

document.fonts.ready.then(() => {
  for (const holder of document.querySelectorAll("[data-chart]")) {
    const name = holder.dataset.chart;
    const rows = figures[name];
    const across = name !== "by_month";
    const values = {
      grid: { color: colour("--line"), drawTicks: false },
      border: { display: false },
      ticks: { maxTicksLimit: 5, padding: 8, callback: (value) => short.format(value) },
    };
    const names = { grid: { display: false }, border: { color: "#93a59d" }, ticks: { autoSkip: false, maxRotation: 0 } };
    if (!across && rows.length > 9) names.ticks = { autoSkip: true, maxRotation: 0 };
    new Chart(holder.querySelector("canvas"), {
      type: "bar",
      data: {
        labels: rows.map((r) => (across ? wrap(r.name) : [month.format(new Date(`${r.name}-15`)), r.name.slice(0, 4)])),
        datasets: [
          {
            data: rows.map((r) => r.total),
            backgroundColor: colour("--leaf"),
            hoverBackgroundColor: colour("--forest"),
            borderRadius: 4,
            maxBarThickness: across ? 20 : 44,
          },
        ],
      },
      options: {
        indexAxis: across ? "y" : "x",
        maintainAspectRatio: false,
        layout: { padding: { right: across ? 44 : 0, top: across ? 0 : 18 } },
        interaction: { mode: "index", axis: across ? "y" : "x", intersect: false },
        scales: across ? { x: values, y: names } : { x: names, y: values },
        plugins: {
          legend: { display: false },
          tooltip: {
            displayColors: false,
            callbacks: {
              title: ([item]) => (across ? rows[item.dataIndex].name : item.chart.data.labels[item.dataIndex].join(" ")),
              label: (item) => `KSh ${exact.format(item.raw)}`,
            },
          },
        },
      },
      plugins: [amounts],
    });
  }
});
