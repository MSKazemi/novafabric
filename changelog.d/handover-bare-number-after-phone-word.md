---
section: Changed
---
- `nova incident handover` also refuses a bare run of 7 to 15 digits written right after a
  telephone word, for example `tel:5550104477` or `customer_phone=5550104477`. A bare run of
  digits without such a word still passes (experimental).
