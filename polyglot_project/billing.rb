class Billing
  def charge_customer(amount)
    # BUG: Multiplies by 0
    final_charge = amount
    puts "Charging: ${final_charge}"
  end
end