const find = (selector) => document.querySelector(selector);
const currency = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", maximumFractionDigits: 0 });
const account = find("#account");
const workspace = find("#workspace");
const messages = find("#messages");
let signingUp = false;
let busy = false;

async function post(path, body, stream = false) {
  const response = await fetch(path, {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", "Accept": stream ? "text/event-stream" : "application/json" },
    body: JSON.stringify(body),
  });
  if (stream && response.ok) return response;
  const result = await response.json();
  if (!response.ok) {
    const error = new Error(result.message || "The request couldn’t be completed.");
    error.code = result.error;
    throw error;
  }
  return result;
}

function signedIn(enabled) {
  account.hidden = enabled;
  workspace.hidden = !enabled;
  find("#sign-out").hidden = !enabled;
  if (!enabled) {
    messages.replaceChildren();
    find("#tool-calls").replaceChildren();
    find("#trace").hidden = true;
    find("#chat-status").textContent = "";
  }
}

function messageNode(message) {
  const node = document.createElement("div");
  const who = document.createElement("strong");
  who.textContent = message.role === "user" ? "You" : "Genie";
  node.classList.add("bubble", message.role);
  node.append(who, document.createTextNode(message.text));
  return node;
}

function render(result) {
  messages.replaceChildren(...result.history.map(messageNode));
  messages.scrollTop = messages.scrollHeight;
  find("#welcome").hidden = result.history.length > 0;
  const { cart, effective } = result.state;
  find("#cart-items").replaceChildren(...cart.items.map((item) => {
    const row = document.createElement("li");
    const price = document.createElement("strong");
    price.textContent = currency.format(item.subtotal);
    row.append(document.createTextNode(`${item.quantity} × ${item.name}`), price);
    return row;
  }));
  find("#empty-cart").hidden = cart.items.length > 0;
  find("#cart-total").hidden = !cart.items.length;
  find("#total").textContent = currency.format(cart.total);
  find("#eta").textContent = `${cart.eta_minutes} min`;
  const dietName = { veg: "Vegetarian", jain: "Jain", eggetarian: "Eggetarian" }[effective.diet];
  find("#limits").textContent = [
    dietName,
    effective.excluded_allergens.length ? `Excludes ${effective.excluded_allergens.join(", ")}` : "",
    `Budget ${currency.format(effective.max_total_price)}`,
    effective.max_eta_minutes ? `Up to ${effective.max_eta_minutes} min` : "",
  ].filter(Boolean).join(" · ");
  const path = result.approval_path || "";
  const approvedLink = /^\/checkout#[A-Za-z0-9_-]{43}$/.test(path);
  find("#review").hidden = !approvedLink;
  find("#review").href = approvedLink ? path : "/checkout";
  find("#confirm").hidden = !approvedLink || result.change_pending;
  find("#confirm-change").hidden = !result.change_pending;
}

async function refresh() {
  try {
    render(await post("/api/genie/state", {}));
    signedIn(true);
  } catch (error) {
    signedIn(false);
    if (error.code !== "BROWSER_SIGN_IN_REQUIRED") find("#account-status").textContent = error.message;
  }
}

find("#account-mode").addEventListener("click", () => {
  signingUp = !signingUp;
  find("#account-title").textContent = signingUp ? "Create your account" : "Sign in to order";
  find("#account-submit").textContent = signingUp ? "Create account" : "Sign in";
  find("#account-mode").textContent = signingUp ? "Use an existing account" : "Create account";
  find("#profile").hidden = !signingUp;
  find("#profile").disabled = !signingUp;
  find("#password").autocomplete = signingUp ? "new-password" : "current-password";
  find("#password").minLength = signingUp ? 10 : 1;
  find("#account-status").textContent = "";
});

find("#account-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  find("#account-submit").disabled = true;
  find("#account-status").textContent = "";
  const credentials = { email: find("#email").value, password: find("#password").value };
  if (signingUp) {
    credentials.profile = {
      city: find("#city").value,
      diet: find("#diet").value,
      allergens: find("#allergens").value.split(",").map((value) => value.trim()).filter(Boolean),
      budget: Number(find("#budget").value),
      address: find("#address").value,
    };
  }
  try {
    await post(signingUp ? "/api/auth/signup" : "/api/auth/login", credentials);
    find("#password").value = "";
    await refresh();
    find("#message").focus();
  } catch (error) {
    find("#account-status").textContent = error.message;
  } finally {
    find("#account-submit").disabled = false;
  }
});

find("#sign-out").addEventListener("click", async () => {
  if (busy) return;
  try {
    await post("/api/auth/logout", {});
    signedIn(false);
  } catch (error) {
    find("#chat-status").textContent = error.message;
  }
});

function showTrace(trace) {
  const step = document.createElement("li");
  step.textContent = `${trace.name.replaceAll("_", " ")} · ${trace.status} · ${trace.elapsed_ms} ms`;
  find("#tool-calls").append(step);
  find("#trace").hidden = false;
}

async function readEvents(response) {
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  let received = false;
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += value;
      let end;
      while ((end = buffer.indexOf("\n\n")) !== -1) {
        const [event, data] = buffer.slice(0, end).split("\n");
        buffer = buffer.slice(end + 2);
        const payload = JSON.parse(data.slice(6));
        if (event === "event: tool") showTrace(payload);
        if (event === "event: reply") {
          render(payload);
          received = true;
        }
        if (event === "event: error") throw new Error(payload.message);
      }
    }
    if (!received) throw new Error("The response was interrupted. Your cart is saved.");
  } finally {
    reader.releaseLock();
  }
}

async function send(text) {
  if (busy || !text.trim()) return;
  busy = true;
  for (const selector of ["#send", "#confirm", "#confirm-change"]) find(selector).disabled = true;
  find("#chat-status").textContent = "Working on your order…";
  find("#tool-calls").replaceChildren();
  find("#trace").hidden = true;
  messages.append(messageNode({ role: "user", text }));
  messages.scrollTop = messages.scrollHeight;
  try {
    await readEvents(await post("/api/genie/chat", { message: text }, true));
    find("#chat-status").textContent = "";
  } catch (error) {
    await refresh();
    find(workspace.hidden ? "#account-status" : "#chat-status").textContent = error.message;
  } finally {
    busy = false;
    for (const selector of ["#send", "#confirm", "#confirm-change"]) find(selector).disabled = false;
  }
}

find("#chat-form").addEventListener("submit", (event) => {
  event.preventDefault();
  if (busy) return;
  const input = find("#message");
  send(input.value.trim());
  input.value = "";
});
find("#confirm").addEventListener("click", () => send("yes"));
find("#confirm-change").addEventListener("click", () => send("confirm change"));
refresh();
