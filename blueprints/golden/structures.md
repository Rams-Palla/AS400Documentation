# Data structure and interface analysis

Records, copybooks, parameters, layout and encoding.

{{claims}}

{{gaps}}

## Content contract

Record layouts; fields, native types, length and precision; identifiers, meanings and source links.

## Illustrative sample

ACCOUNT contains ACCTID (character, length 12), the lookup key. BALANCE is packed decimal (precision 11, scale 2).

## Section acceptance

Show native declaration sizes, precision, scale and exact excerpts. Report inheritance provenance, qualification and consumer lineage. Do not assume storage offsets.

Maintenance requirements: Describe field formats, positions, validation, transformations, consuming program, destination and error handling when sourced. Treat unresolved offsets and encoding separately.
