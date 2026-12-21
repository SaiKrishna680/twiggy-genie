const confirmationId = location.hash.slice(1);
const statusMessage = document.querySelector("#status");
const signIn = document.querySelector("#sign-in");
const review = document.querySelector("#review");
const approve = document.querySelector("#approve");
const items = document.querySelector("#items");
const currency = new Intl.NumberFormat("en-IN", {
  style: "currency",
  currency: "INR",
  maximumFractionDigits: 0,
});

async function post(url, body) {
  const response = await fetch(url, {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const result = await response.json();
  if (!response.ok) {
    const error = new Error(result.message || "Checkout is temporarily unavailable.");
    error.code = result.error;
    throw error;
  }
  return result;
}

function render(cart) {
  signIn.hidden = true;
  review.hidden = false;
  items.replaceChildren(...cart.items.map((item) => {
    const row = document.createElement("li");
    const name = document.createElement("span");
    const price = document.createElement("strong");
    name.textContent = `${item.quantity} × ${item.name}`;
    price.textContent = currency.format(item.subtotal);
    row.append(name, price);
    return row;
  }));
  document.querySelector("#total").textContent = currency.format(cart.total);
  document.querySelector("#eta").textContent = `${cart.eta_minutes} min`;
  document.querySelector("#address").textContent = cart.address;

  approve.hidden = cart.ready_to_place;
  approve.dataset.step = cart.approved ? "approve_high_value" : "approve_cart";
  approve.textContent = cart.approved ? "Confirm order over ₹2,000" : "Approve this cart";
  if (cart.ready_to_place) {
    statusMessage.textContent = "Cart approved. Return to your assistant to place the order.";
  } else if (cart.approved) {
    statusMessage.textContent = "This order needs a second approval because the total exceeds ₹2,000.";
  } else {
    statusMessage.textContent = "Check the items, total and delivery address before you approve.";
  }
}

function showError(error) {
  if (error.code === "BROWSER_SIGN_IN_REQUIRED") {
    signIn.hidden = false;
    review.hidden = true;
    statusMessage.textContent = "Sign in with the account you used to build this cart.";
    return;
  }
  if (["INVALID_CONFIRMATION", "STALE_CONFIRMATION", "BUDGET_EXCEEDED"].includes(error.code)) {
    signIn.hidden = true;
    review.hidden = true;
    statusMessage.textContent = `${error.message}. Ask your assistant for a fresh preview.`;
    return;
  }
  statusMessage.textContent = error.message;
}

async function refresh() {
  try {
    render(await post("/api/checkout/review", { confirmation_id: confirmationId }));
  } catch (error) {
    showError(error);
  }
}

signIn.addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = signIn.querySelector("button");
  const password = document.querySelector("#password");
  button.disabled = true;
  try {
    await post("/api/auth/login", {
      email: document.querySelector("#email").value,
      password: password.value,
    });
    password.value = "";
    await refresh();
  } catch (error) {
    showError(error);
  } finally {
    button.disabled = false;
  }
});

approve.addEventListener("click", async () => {
  approve.disabled = true;
  try {
    render(await post("/api/checkout/approve", {
      confirmation_id: confirmationId,
      step: approve.dataset.step,
    }));
  } catch (error) {
    showError(error);
  } finally {
    approve.disabled = false;
  }
});

if (/^[A-Za-z0-9_-]{43}$/.test(confirmationId)) {
  refresh();
} else {
  statusMessage.textContent = "Open the checkout link from your assistant to review a cart.";
}
