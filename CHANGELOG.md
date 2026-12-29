# Changelog

## 0.1.0a3 / v0.1.0-alpha.3

- Hand an active task to a named owner in one transaction. The recipient gets a new generation and the task retains its latest declared checkpoint. The previous owner's token is fenced immediately.

## 0.1.0a2 / v0.1.0-alpha.2

### English

- Filter paginated status results by exact owner, business state and/or observed lease state, including expired and clock_unknown. Owner does not imply an active lease.

### Türkçe

- Sayfalı durum sonuçları tam sahip adı, iş durumu ve/veya gözlemlenen kira durumuna göre filtrelenebilir. expired ve clock_unknown da desteklenir. Sahip adı, kira süresinin aktif olduğunu kanıtlamaz.

## 0.1.0a1 / v0.1.0-alpha.1

Initial alpha coordination core: one local SQLite authority, bounded task declarations, finite leases, cooperative fencing generations, revision/instruction checks, retained checkpoint metadata, read-only status/event/export operations and historical idempotency receipts.

Canonical path/file identity/schema checks fail closed. The runtime has no third-party dependencies. Same-file-identity snapshot overwrite and filesystem rollback are unsupported restore boundaries. Public hosted support and package-registry availability must be established by the actual release, not inferred from this source.
