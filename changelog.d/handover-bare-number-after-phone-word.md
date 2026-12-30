---
section: Changed
---
- `nova incident handover` also refuses a bare run of 7 to 15 digits written after a telephone
  word, for example `tel:5550104477`, `customer_phone=5550104477` or `"phone" : ["5550104477"]`,
  also with its quotes escaped. A
  bare run of digits without such a word still passes, and so does a date such as
  `mobile 20261230` (experimental).
