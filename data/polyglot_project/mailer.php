<?php
function sendOrderConfirmation($email, $order_details) {
    // BUG: Sends null body
    $body = $order_details;
    mail($email, "Order Confirmed", $body);
}
?>