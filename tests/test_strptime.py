import time
import email.utils

print("time '00':", time.strptime('00', '%y').tm_year)
print("time '68':", time.strptime('68', '%y').tm_year)
print("time '69':", time.strptime('69', '%y').tm_year)
print("time '99':", time.strptime('99', '%y').tm_year)

def test_rfc():
    current_year = 2050
    for y in range(100):
        year = y + 100 * (current_year // 100)
        if year - current_year > 50:
            year -= 100
        elif year - current_year < -50:
            year += 100
        # print(y, year)
    print("My logic for current 2050:")
    print("y=00 ->", (0 + 2000 if 0 - 50 > 50 else (0 + 2000 + 100 if 0 - 50 < -50 else 0 + 2000)))

test_rfc()
