/* SafeTrade frontend.
   The server verifies everything. The browser never decides who may
   do what, and it never creates a release payment. It only carries
   the Pi access token and the Pi payment identifier to the server. */
(function () {
  "use strict";
  var accessToken = null;
  var username = null;

  function el(id) { return document.getElementById(id); }
  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }
  function authHeaders() {
    return accessToken
      ? { "Content-Type": "application/json", "Authorization": "Bearer " + accessToken }
      : { "Content-Type": "application/json" };
  }
  function needSignIn() {
    if (!accessToken) { alert("Sign in with Pi first."); return true; }
    return false;
  }

  function initPi() {
    if (window.Pi) {
      try { Pi.init({ version: "2.0" }); } catch (e) { /* SDK not ready */ }
    }
  }

  el("signin").addEventListener("click", function () {
    if (!window.Pi) { alert("Pi SDK did not load. Open this page in Pi Browser."); return; }
    Pi.authenticate(["username", "payments", "wallet_address"], function (auth) {
      accessToken = auth.accessToken;
      username = auth.user && auth.user.username;
      el("who").textContent = username
        ? "Signed in as @" + username + " — confirmed by Pi."
        : "Signed in.";
    }, function (err) {
      alert("Sign in failed: " + (err && err.message ? err.message : err));
    });
  });

  el("list-form").addEventListener("submit", function (ev) {
    ev.preventDefault();
    if (needSignIn()) return;
    var body = {
      title: el("title").value.trim(),
      description: el("description").value.trim(),
      price_pi: parseFloat(el("price").value)
    };
    fetch("/api/listings", {
      method: "POST", headers: authHeaders(), body: JSON.stringify(body)
    }).then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
    .then(function (res) {
      if (!res.ok) { el("list-msg").textContent = "Could not create listing: " + (res.j.detail || "error"); return; }
      el("list-msg").textContent = "Listing created. Trade id: " + res.j.listing.id;
      el("list-form").reset();
      loadListings();
    }).catch(function (e) { el("list-msg").textContent = "Network error: " + e.message; });
  });

  function loadListings() {
    fetch("/api/listings").then(function (r) { return r.json(); })
    .then(function (data) {
      var box = el("listings");
      var items = data.listings || [];
      if (!items.length) { box.innerHTML = "<p>No open listings yet. Be the first to list something.</p>"; return; }
      box.innerHTML = items.map(function (t) {
        return "<article class='listing'><h3>" + esc(t.title) + "</h3>"
          + "<p>" + esc(t.description || "") + "</p>"
          + "<p><strong>" + esc(t.price_pi) + " Pi</strong> · seller @" + esc(t.seller) + "</p>"
          + "<p>Trade id: " + esc(t.id) + "</p>"
          + "<button type='button' data-buy='" + esc(t.id) + "' data-price='" + esc(t.price_pi) + "'>Buy with Pi (escrow)</button>"
          + "</article>";
      }).join("");
      box.querySelectorAll("[data-buy]").forEach(function (btn) {
        btn.addEventListener("click", function () { buy(btn.getAttribute("data-buy"), parseFloat(btn.getAttribute("data-price"))); });
      });
    }).catch(function () { el("listings").innerHTML = "<p>Could not load listings.</p>"; });
  }

  function buy(tradeId, price) {
    if (needSignIn()) return;
    if (!window.Pi) { alert("Pi SDK did not load. Open this page in Pi Browser."); return; }
    Pi.createPayment({
      amount: price,
      memo: "SafeTrade escrow " + tradeId,
      metadata: { trade: tradeId }
    }, {
      onReadyForServerApproval: function (paymentId) {
        fetch("/api/trades/" + tradeId + "/pay", {
          method: "POST", headers: authHeaders(),
          body: JSON.stringify({ payment_id: paymentId })
        }).then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
        .then(function (res) {
          if (!res.ok) { alert("Escrow payment was not accepted: " + (res.j.detail || "error")); return; }
          alert("Paid into escrow. The seller will now deliver. Trade id: " + tradeId);
          loadListings();
        });
      },
      onReadyForServerCompletion: function (paymentId, txid) {},
      onCancel: function () { alert("Payment cancelled. Nothing was charged."); },
      onError: function (err) { alert("Payment failed: " + (err && err.message ? err.message : err)); }
    });
  }

  el("refresh").addEventListener("click", loadListings);

  el("trade-form").addEventListener("submit", function (ev) {
    ev.preventDefault();
    var tid = el("trade-id").value.trim();
    if (!tid) return;
    fetch("/api/trades/" + encodeURIComponent(tid)).then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
    .then(function (res) {
      var out = el("trade-out");
      if (!res.ok) { out.innerHTML = "<p>Trade not found.</p>"; return; }
      var t = res.j.trade;
      var html = "<article class='listing'><h3>" + esc(t.title) + "</h3>"
        + "<p>Status: <strong>" + esc(t.status) + "</strong></p>"
        + "<p>Price: " + esc(t.price_pi) + " Pi · seller @" + esc(t.seller)
        + (t.buyer ? " · buyer @" + esc(t.buyer) : "") + "</p>";
      if (t.status === "paid") html += "<button type='button' data-act='deliver'>Mark delivered (seller)</button>";
      if (t.status === "delivered") html += "<button type='button' data-act='confirm'>Confirm receipt and release Pi (buyer)</button>";
      if (t.status === "paid" || t.status === "delivered") html += "<button type='button' data-act='dispute'>Open a dispute</button>";
      if (t.status === "listed") html += "<button type='button' data-act='cancel'>Cancel listing</button>";
      html += "</article>";
      out.innerHTML = html;
      out.querySelectorAll("[data-act]").forEach(function (btn) {
        btn.addEventListener("click", function () { tradeAction(t.id, btn.getAttribute("data-act")); });
      });
    });
  });

  function tradeAction(tid, action) {
    if (needSignIn()) return;
    var url = "/api/trades/" + tid + "/" + action;
    var body = {};
    if (action === "dispute") {
      var reason = prompt("What went wrong? The Pi stays held until the dispute is resolved.");
      if (!reason) return;
      body = { reason: reason };
    }
    fetch(url, { method: "POST", headers: authHeaders(), body: JSON.stringify(body) })
    .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
    .then(function (res) {
      if (!res.ok) { alert("That did not work: " + (res.j.detail || "error")); return; }
      alert("Done. Trade is now: " + res.j.trade.status);
      el("trade-id").value = tid;
      el("trade-form").dispatchEvent(new Event("submit"));
      loadListings();
    });
  }

  initPi();
  loadListings();
})();
