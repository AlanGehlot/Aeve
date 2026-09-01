import datetime
for current_year in [2024, 2099, 2005]:
    print(f"Current Year: {current_year}")
    current_century = current_year - (current_year % 100)
    for yr in [20, 74, 75, 99, 0, 1]:
        year = yr
        if year - (current_year % 100) > 50:
            year += current_century - 100
        elif year - (current_year % 100) < -50:
            year += current_century + 100
        else:
            year += current_century
        print(f"  {yr:02d} -> {year} (diff: {year - current_year})")
