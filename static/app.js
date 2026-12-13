// Shared helpers for the Apartment Tracker UI.

function escapeHtml(s) {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

function fmtPrice(v) {
  return v == null || v === "" ? "" : "$" + Number(v).toLocaleString() + "/mo";
}

function makeMap(elementId, opts) {
  const map = L.map(elementId, opts || {}).setView([45.5152, -122.6784], 11);
  L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19,
    attribution: "&copy; OpenStreetMap contributors",
  }).addTo(map);
  return map;
}

// Full-screen map page.
function initMap() {
  const map = makeMap("map");
  const markers = window.MARKERS || [];
  const bounds = [];
  const byId = {};
  markers.forEach(function (m) {
    const lines = [
      "<b>" + escapeHtml(m.name) + "</b>",
      escapeHtml(m.address),
      [fmtPrice(m.price), m.beds != null ? m.beds + " bd" : "", m.baths != null ? m.baths + " ba" : "", m.sqft != null ? m.sqft + " sqft" : ""].filter(Boolean).join(" · "),
      '<a href="/listing/' + m.id + '">Open →</a>',
    ];
    const mk = L.marker([m.lat, m.lng]).addTo(map).bindPopup(lines.join("<br>"));
    byId[m.id] = mk;
    bounds.push([m.lat, m.lng]);
  });
  if (bounds.length) map.fitBounds(bounds, { padding: [40, 40], maxZoom: 15 });
  window._mapMarkers = byId;
}

// Hybrid list + map page.
function initHybrid() {
  const map = makeMap("map");
  const markers = window.MARKERS || [];
  const bounds = [];
  const byId = {};
  markers.forEach(function (m) {
    const mk = L.marker([m.lat, m.lng]).addTo(map).bindPopup(
      "<b>" + escapeHtml(m.name) + "</b><br>" + escapeHtml(m.address) +
      '<br><a href="/listing/' + m.id + '">Open →</a>'
    );
    byId[m.id] = mk;
    bounds.push([m.lat, m.lng]);
  });
  if (bounds.length) map.fitBounds(bounds, { padding: [40, 40], maxZoom: 15 });
  window._mapMarkers = byId;

  document.querySelectorAll(".hybrid-item").forEach(function (el) {
    el.addEventListener("click", function () {
      const id = Number(el.dataset.id);
      const mk = byId[id];
      if (!mk) return;
      document.querySelectorAll(".hybrid-item").forEach(function (x) { x.classList.remove("active"); });
      el.classList.add("active");
      map.setView(mk.getLatLng(), 16, { animate: true });
      mk.openPopup();
      el.scrollIntoView({ behavior: "smooth", block: "nearest" });
    });
  });
}

// Compare selection on the homepage.
function initCompare() {
  const btn = document.getElementById("compare-btn");
  if (!btn) return;
  btn.addEventListener("click", function () {
    const ids = [];
    document.querySelectorAll(".compare-check:checked").forEach(function (c) { ids.push(c.value); });
    if (ids.length < 2) { alert("Select at least two listings to compare."); return; }
    window.location.href = "/compare?ids=" + ids.join(",");
  });
}

document.addEventListener("DOMContentLoaded", function () {
  initCompare();
});
