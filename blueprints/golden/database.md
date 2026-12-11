# Database and data model

Fields, keys, files, database operations and relationships.

{{claims}}

{{gaps}}

## Content contract

Entity catalog and fields; file usage; declared and inferred relationships with source links.

## Illustrative sample

ACCTIX is a logical access path over ACCOUNTS keyed by ACCTID. This does not establish a relational foreign key.

## Section acceptance

Separate DDS access paths, declared SQL constraints, source operations and inferred relationships. Avoid unsupported cardinality, keys or concurrency claims.

Maintenance requirements: Describe logical business entities, keys, join fields, cardinality where established, logical access paths, financial/data dependencies and change impact. Explain program-enforced rules separately from database constraints. Verify each CRUD target and operation at the statement.
