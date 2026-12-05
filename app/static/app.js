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

  var pendingIncompletePayment = null;

  function isSandbox() {
    /* The Staging (Testnet) app runs inside the Pi Sandbox iframe;
     * the Production (Mainnet) app runs top level in Pi Browser.
     * The SDK must be told which one it is, or sign-in never
     * completes. A cross-origin frame read throws, which itself
     * means we are inside the Sandbox iframe. A real phone in Pi
     * Browser does not always report the iframe the same way a
     * desktop browser does, so also check the referrer and the
     * ancestor origins for sandbox.minepi.com. */
    try {
      if (window.self !== window.top) return true;
    } catch (e) {
      return true;
    }
    try {
      if (document.referrer && document.referrer.indexOf("sandbox.minepi.com") !== -1) return true;
    } catch (e) { /* ignore */ }
    try {
      var origins = window.location.ancestorOrigins;
      if (origins) {
        for (var i = 0; i < origins.length; i++) {
          if (origins[i].indexOf("sandbox.minepi.com") !== -1) return true;
        }
      }
    } catch (e) { /* ignore */ }
    return false;
  }

  function onIncompletePaymentFound(payment) {
    /* The SDK calls this when an earlier payment was interrupted.
     * We cannot finish it yet: the server needs a Pi access token
     * and we only get one once sign-in completes. So remember it
     * and resolve it right after sign-in. */
    if (payment && payment.identifier) {
      pendingIncompletePayment = payment;
    }
  }

  function initPi() {
    if (!window.Pi) {
      el("who").textContent = "Pi SDK did not load. Open this page in Pi Browser.";
      return;
    }
    try {
      Pi.init({ version: "2.0", sandbox: isSandbox() });
      el("who").textContent = "Not signed in. Environment: " + (isSandbox() ? "Sandbox (Testnet)" : "Mainnet") + ".";
    } catch (e) {
      el("who").textContent = "Pi could not start: " + (e && e.message ? e.message : String(e));
    }
  }

  async function resolveIncompletePayment() {
    /* A payment interrupted mid-flight: ask the server to verify
     * it. The server rejects replays, so this is safe to retry. */
    var payment = pendingIncompletePayment;
    pendingIncompletePayment = null;
    if (!payment || !payment.identifier) return;
    var tradeId = payment.metadata && payment.metadata.trade;
    if (!tradeId) return;
    try {
      var r = await fetch("/api/trades/" + encodeURIComponent(tradeId) + "/pay", {
        method: "POST", headers: authHeaders(),
        body: JSON.stringify({ payment_id: payment.identifier })
      });
      var j = await r.json();
      if (r.ok) {
        el("who").textContent = "Unfinished payment recorded. Trade " + tradeId + " is now: " + (j.trade && j.trade.status);
        loadListings();
      }
    } catch (e) { /* leave it; the buyer can retry from the trade view */ }
  }

  el("signin").addEventListener("click", async function () {
    if (!window.Pi) {
      el("who").textContent = "Pi SDK did not load. Open this page in Pi Browser.";
      return;
    }
    el("who").textContent = "Signing in with Pi…";
    var auth;
    try {
      /* Scopes match PioneerDesk (username, payments) plus
       * wallet_address, which the server needs to record so it can
       * pay this user later. Pi has no username lookup, so the
       * wallet address is only learned at sign-in. The sign-in
       * must not hang silently: if Pi does not answer in 30
       * seconds, say so plainly instead of spinning forever. */
      auth = await Promise.race([
        Pi.authenticate(
          ["username", "payments", "wallet_address"],
          onIncompletePaymentFound
        ),
        new Promise(function (_, reject) {
          setTimeout(function () {
            reject(new Error("Pi did not answer. Open this page inside Pi Browser, from the Sandbox link, and try again."));
          }, 30000);
        })
      ]);
    } catch (err) {
      var msg = err && err.message ? err.message : String(err);
      el("who").textContent = "Sign in failed: " + msg;
      return;
    }
    if (!auth || !auth.user || !auth.user.username || !auth.accessToken) {
      el("who").textContent = "Sign in failed: Pi did not return a username and token.";
      return;
    }
    accessToken = auth.accessToken;
    username = auth.user.username;
    el("who").textContent = "Signed in as @" + username + " — confirmed by Pi.";
    el("admin-card").hidden = false;
    /* Temporary diagnostic: show exactly what Pi returned, so we
     * can see whether the wallet address is present and under
     * what key. Remove once the wallet address is captured. */
    el("who").textContent = "Signed in as @" + username + " — confirmed by Pi. Pi returned: " + JSON.stringify(auth.user);
    /* Register this user on the server, so the server knows their
     * app-specific uid and wallet address and can pay them. The
     * server verifies the token itself; the wallet address is the
     * only part the client supplies. Show the result plainly: if
     * registration fails, the admin cannot pay this user, so the
     * reason must be visible, not swallowed. */
    try {
      var reg = await fetch("/api/register", {
        method: "POST", headers: authHeaders(),
        body: JSON.stringify({
          wallet_address: auth.user.wallet_address || null
        })
      });
      var regJson = await reg.json().catch(function () { return {}; });
      if (reg.ok && regJson.user) {
        el("who").textContent = "Signed in as @" + username + " — confirmed by Pi. Registered on the server, the admin can pay you.";
      } else {
        el("who").textContent = "Signed in as @" + username + " — confirmed by Pi. Registration failed: " + (regJson.detail || ("server said " + reg.status)) + ". Tell the admin.";
      }
    } catch (e) {
      el("who").textContent = "Signed in as @" + username + " — confirmed by Pi. Registration failed: " + e.message + ". Tell the admin.";
    }
    await resolveIncompletePayment();
  });

  el("admin-form").addEventListener("submit", async function (ev) {
    ev.preventDefault();
    if (needSignIn()) return;
    var names = el("admin-recipients").value.split(/\r?\n/)
      .map(function (s) { return s.trim(); })
      .filter(function (s) { return s.length > 0; });
    var amount = parseFloat(el("admin-amount").value);
    el("admin-msg").textContent = "Sending…";
    try {
      var r = await fetch("/api/admin/testnet-payments", {
        method: "POST", headers: authHeaders(),
        body: JSON.stringify({ recipients: names, amount_pi: amount })
      });
      var j = await r.json();
      if (!r.ok) {
        el("admin-msg").textContent = "Could not send: " + (j.detail || "error");
        return;
      }
      el("admin-msg").textContent = (j.results || []).map(function (x) {
        return x.ok
          ? x.username + ": paid, " + x.payment_id
          : x.username + ": failed, " + (x.error || "error");
      }).join("\n");
    } catch (e) {
      el("admin-msg").textContent = "Network error: " + e.message;
    }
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
