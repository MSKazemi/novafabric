---
section: Security
---

- **Capsules mask a secret after an arrow, `:=` or `==`** (works today; rule pack 0.15.2). In captured text such as
  `:password => "x"`, `'api_key' => 'x'`, `token := "x"` or `[password] => x`, and in a PHP dump
  (`["password"]=> string(15) "x"`), the value was stored in clear. The same length and character limits apply as after
  `password=`. Earlier capsules may hold such a value, so check them before you pass them on. Support bundles, `nova serve`
  error logs and SIEM exports also mask the value in such a PHP dump now: they replaced only the word `string(15)`.
