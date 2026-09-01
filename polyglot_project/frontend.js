function processCheckout(cart) {
    // BUG: Allows checkout when empty, blocks when full
    if (cart.length > 0) {
        startPaymentFlow(cart);
    } else {
        showError("Cart must have items!");
    }
}
function startPaymentFlow(cart) { console.log("Paying..."); }
function showError(msg) { console.error(msg); }