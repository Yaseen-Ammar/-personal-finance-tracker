# Files

- [Data Model and Schema](data-model.md) - The six SQLAlchemy tables behind Ledgerly (users, accounts, categories, transactions, transfers, budgets), how composite foreign keys enforce per-user ownership in MySQL, money and enum column types, delete semantics, and how the two Alembic revisions built the schema.
- [Application Architecture](overview.md) - How the Ledgerly Flask app is assembled and layered. Covers the application factory, extension wiring, blueprint map, thin routes that call services, the ServiceError/flash convention, ownership and commit helpers, Jinja globals, and the after-request security headers.
