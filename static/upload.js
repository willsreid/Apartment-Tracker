(function () {
  'use strict';

  var fileInput = document.getElementById('file');
  var startBtn = document.getElementById('start');
  var listEl = document.getElementById('file-list');
  var statusEl = document.getElementById('status');
  var barEl = document.getElementById('bar');
  var resultsEl = document.getElementById('results');

  function refreshSelection() {
    var n = (fileInput && fileInput.files) ? fileInput.files.length : 0;
    listEl.textContent = n ? (n + ' screenshot' + (n > 1 ? 's' : '') + ' selected') : '';
    return n;
  }

  if (fileInput) {
    fileInput.addEventListener('change', refreshSelection);
  }

  function loadImage(file) {
    return new Promise(function (resolve, reject) {
      var url = URL.createObjectURL(file);
      var img = new Image();
      img.onload = function () { URL.revokeObjectURL(url); resolve(img); };
      img.onerror = function (e) { URL.revokeObjectURL(url); reject(e); };
      img.src = url;
    });
  }

  function scaledCanvas(img, maxDim) {
    var w = img.naturalWidth || img.width;
    var h = img.naturalHeight || img.height;
    var scale = Math.min(1, maxDim / Math.max(w, h));
    var cw = Math.max(1, Math.round(w * scale));
    var ch = Math.max(1, Math.round(h * scale));
    var c = document.createElement('canvas');
    c.width = cw; c.height = ch;
    c.getContext('2d').drawImage(img, 0, 0, cw, ch);
    return c;
  }

  function setProgress(done, total) {
    var pct = total ? Math.round(done / total * 100) : 0;
    barEl.style.width = pct + '%';
    statusEl.textContent = 'Processing ' + done + ' of ' + total + '…';
  }

  function addResult(className, text) {
    var div = document.createElement('div');
    div.className = 'result ' + className;
    div.textContent = text;
    resultsEl.appendChild(div);
  }

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  }

  startBtn.addEventListener('click', function () {
    var files = fileInput && fileInput.files ? Array.prototype.slice.call(fileInput.files) : [];
    if (!files.length) {
      listEl.textContent = 'Choose at least one screenshot first.';
      return;
    }
    if (!window.Tesseract) {
      addResult('err', 'Could not load the OCR engine. Check your connection and reload the page.');
      return;
    }

    startBtn.disabled = true;
    resultsEl.innerHTML = '';
    var total = files.length;
    var done = 0;
    var worker = null;

    window.Tesseract.createWorker('eng')
      .then(function (w) {
        worker = w;
        return files.reduce(function (chain, file) {
          return chain.then(function () {
            return processOne(file);
          });
        }, Promise.resolve());
      })
      .then(function () {
        statusEl.textContent = 'Done.';
        barEl.style.width = '100%';
      })
      .catch(function (e) {
        statusEl.textContent = '';
        addResult('err', 'Something went wrong: ' + (e && e.message ? e.message : e));
      })
      .finally(function () {
        if (worker) { worker.terminate().catch(function () {}); }
        startBtn.disabled = false;
        setProgress(total, total);
        listEl.textContent = '';
      });

    function processOne(file) {
      setProgress(done, total);
      return loadImage(file)
        .then(function (img) {
          var ocrCanvas = scaledCanvas(img, 1600);
          return worker.recognize(ocrCanvas).then(function (res) {
            var text = (res && res.data && res.data.text) || '';
            var storeCanvas = scaledCanvas(img, 1200);
            var thumbCanvas = scaledCanvas(img, 320);
            var imageB64 = storeCanvas.toDataURL('image/jpeg', 0.85);
            var thumbB64 = thumbCanvas.toDataURL('image/jpeg', 0.8);
            return postListing({ text: text, image_b64: imageB64, thumb_b64: thumbB64 });
          });
        })
        .then(function (result) {
          done += 1;
          setProgress(done, total);
          if (result.status === 'duplicate') {
            addResult('dup', 'Duplicate: ' + (result.address || 'same address') +
              ' — <a href="/listing/' + result.id + '">view</a>');
          } else {
            addResult('ok', 'Added: ' + (result.name || result.address || ('Listing ' + result.id)) +
              ' — <a href="/listing/' + result.id + '">view</a>');
          }
        })
        .catch(function (e) {
          done += 1;
          setProgress(done, total);
          addResult('err', 'Failed: ' + (e && e.message ? e.message : e));
        });
    }

    function postListing(payload) {
      return fetch('/api/listings', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      }).then(function (r) {
        var ct = r.headers.get('content-type') || '';
        if (ct.indexOf('application/json') === -1) {
          // Likely redirected to the login page.
          window.location.href = '/login';
          throw new Error('Not signed in.');
        }
        return r.json();
      });
    }
  });

  refreshSelection();
})();
