(function () {
  'use strict';

  var map = null;
  var markers = null;

  function initMap() {
    if (!window.L || map) return;
    map = L.map('map').setView([45.52, -122.68], 11);
    L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
      attribution: '&copy; OpenStreetMap contributors',
      maxZoom: 18,
    }).addTo(map);
    markers = L.layerGroup().addTo(map);
  }

  function money(v) {
    return v == null ? '—' : '$' + Number(v).toLocaleString();
  }
  function fmtNum(v) {
    return (v == null || v === '') ? '—' : String(v);
  }
  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function render(rows) {
    var list = document.getElementById('list');
    if (!rows.length) {
      list.innerHTML = '<div class="card"><p class="muted">No listings yet. ' +
        '<a href="/upload">Upload screenshots</a> to get started.</p></div>';
    } else {
      list.innerHTML = rows.map(function (r) {
        var img = r.has_image
          ? '<img src="/thumb/' + r.id + '" alt="">'
          : '<img src="" alt="" style="visibility:hidden">';
        var review = r.needs_review ? ' <span class="badge">review</span>' : '';
        var title = esc(r.name || r.address || ('Listing ' + r.id));
        return '<a class="listing" href="/listing/' + r.id + '">' + img +
          '<div class="info"><div class="title">' + title + review + '</div>' +
          '<div class="addr">' + esc(r.address) + '</div>' +
          '<div class="meta">' + money(r.price) + ' · ' + fmtNum(r.beds) + ' bd · ' +
          fmtNum(r.baths) + ' ba' + (r.sqft ? ' · ' + fmtNum(r.sqft) + ' ft²' : '') +
          ' · ' + esc(r.status || '') + '</div></div></a>';
      }).join('');
    }

    if (markers) {
      markers.clearLayers();
      rows.forEach(function (r) {
        if (r.latitude != null && r.longitude != null) {
          var label = esc(r.name || r.address);
          var popup = '<b>' + label + '</b><br>' + esc(r.address || '') +
            '<br>' + money(r.price) + ' · <a href="/listing/' + r.id + '">View</a>';
          L.marker([r.latitude, r.longitude]).bindPopup(popup).addTo(markers);
        }
      });
    }
  }

  function load() {
    var params = new URLSearchParams();
    var q = (document.getElementById('q').value || '').trim();
    var status = document.getElementById('status').value;
    var review = document.getElementById('review').checked;
    var minPrice = (document.getElementById('min_price').value || '').trim();
    var maxPrice = (document.getElementById('max_price').value || '').trim();
    var minBeds = (document.getElementById('min_beds').value || '').trim();
    var minSqft = (document.getElementById('min_sqft').value || '').trim();
    if (q) params.set('q', q);
    if (status) params.set('status', status);
    if (review) params.set('review', '1');
    if (minPrice) params.set('min_price', minPrice);
    if (maxPrice) params.set('max_price', maxPrice);
    if (minBeds) params.set('min_beds', minBeds);
    if (minSqft) params.set('min_sqft', minSqft);

    fetch('/api/listings?' + params.toString())
      .then(function (r) { return r.json(); })
      .then(function (rows) {
        render(rows);
        initMap();
        if (map && rows.length) {
          var withGeo = rows.filter(function (r) { return r.latitude != null; });
          if (withGeo.length) {
            var bounds = L.latLngBounds(withGeo.map(function (r) { return [r.latitude, r.longitude]; }));
            map.fitBounds(bounds, { padding: [30, 30], maxZoom: 14 });
          }
        }
      })
      .catch(function (e) {
        document.getElementById('list').innerHTML =
          '<div class="card"><p class="muted">Could not load listings.</p></div>';
      });
  }

  var debounceTimer = null;
  document.addEventListener('DOMContentLoaded', function () {
    initMap();
    load();
    document.getElementById('q').addEventListener('input', function () {
      clearTimeout(debounceTimer);
      debounceTimer = setTimeout(load, 300);
    });
    document.getElementById('status').addEventListener('change', load);
    document.getElementById('review').addEventListener('change', load);
    ['min_price', 'max_price', 'min_beds', 'min_sqft'].forEach(function (id) {
      document.getElementById(id).addEventListener('input', function () {
        clearTimeout(debounceTimer);
        debounceTimer = setTimeout(load, 400);
      });
    });
    document.getElementById('refetch').addEventListener('click', function () {
      var btn = document.getElementById('refetch');
      btn.disabled = true;
      btn.textContent = '↻ Re-fetching…';
      fetch('/api/refetch', { method: 'POST' })
        .then(function (r) { return r.json(); })
        .then(function () { load(); })
        .catch(function () {})
        .then(function () {
          btn.disabled = false;
          btn.textContent = '↻ Re-fetch';
        });
    });
  });
})();
