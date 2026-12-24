---
section: Security
---

- **Messages no longer show a password that is part of an endpoint URL or a DSN** (works today). A key in the path of an
  endpoint URL is still shown.
  - `nova server revoke-token` names the server without user info, query or fragment, in errors and in the
    confirmation. It prints the server's answer on one line, without control characters.
  - `nova storage validate` and `nova export-blob --dest s3://…` leave out the S3 client's own text when the
    endpoint URL holds user info, a query or a fragment, or is malformed. This includes an endpoint that is set in the
    AWS config file. For any other endpoint the text is unchanged.
  - `nova restore`, `nova backup create --profile pg` and `nova doctor --check-storage` say that a DSN could not be
    parsed without quoting it, and replace the password in what the database and its client tools report. When the
    password holds an unescaped `@`, that text is left out, because the database client reads a part of it as the host.
- **The password of a DSN stays out of the arguments of `pg_dump`, `pg_restore` and `psql` in more cases** (works today).
  A URL password with an unescaped `#` or `?`, and a keyword password that contains `://`, were passed on in the
  arguments. A DSN whose password cannot be located, for example one with an unescaped `/`, is now refused with the
  advice to percent-encode it. So is one with an unescaped `@` in the database name of a URL, and one whose `host` or
  `dbname` is itself a DSN (a URL, or `key=value` pairs with a password), also in the path of a URL. The same holds
  for a password inside the value of any other key, as in `port=5432;password=…`: separate the pairs with spaces.
  A `port` that is not a number is refused too, and so is a `;`, `&` or `=` in a key with a fixed form such as `sslmode`,
  or a `;` followed by another pair in `host` or `user`, so a misspelled `port=5432;pass=…` or `host=db;pass=…` is not
  passed on either.
  Other secrets, such as the passphrase of a client key (`sslpassword`) and `oauth_client_secret`, are still passed on
  in the arguments, because there is no environment variable for them.
