On-call runbook for the order service.

The order service checks a signed service token on every call from the storefront
API. If orders fail with UNAUTHENTICATED, restart the storefront API so that it
gets a new token.
