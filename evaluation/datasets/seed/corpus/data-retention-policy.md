# Data Retention Policy (POL-DR-07)

> Seed evaluation fixture. Northwind Logistics is a fictional company; this document exists only to
> smoke-test the SmartDocs retrieval evaluation pipeline.

Owner: Data Protection Office. Version 3. Applies to all data held by Northwind Logistics in any
system, including backups and archives.

## 1. Principles

Data is kept only as long as it is needed for the purpose it was collected for, or as long as the
law requires. When a retention period ends, the data is deleted or irreversibly anonymized within
30 days. System owners are responsible for implementing the retention periods below in their
systems.

## 2. Retention schedule

| Record type | Retention period |
| --- | --- |
| Payment transaction records | 7 years after the end of the financial year |
| Customer account data | Until account closure plus 2 years |
| Shipment tracking events | 18 months |
| Application logs | 30 days |
| Audit logs | 1 year |
| Database backups | 35 days |

Payment transaction records are kept for 7 years after the end of the financial year to meet tax
and accounting obligations. Audit logs are kept for 1 year and must be stored in write-once storage
so that they cannot be altered. Application logs are kept for 30 days and must not contain card
numbers, passwords or authentication tokens.

## 3. Legal hold

When litigation or a regulatory investigation is expected, the legal team can place a legal hold on
specific records. Records under legal hold are excluded from deletion until the legal team releases
the hold, even if their retention period has ended.

## 4. Deletion requests

Customers may ask for their personal data to be deleted. Deletion requests are completed within 30
days of verification of the customer's identity. Data that must be retained by law, such as payment
transaction records, is not deleted but is restricted so that it is used only for that legal
purpose.

## 5. Exceptions

Exceptions to this policy must be approved in writing by the data protection officer and are
reviewed every 12 months. Requests for exceptions are submitted through the data protection
office's ticket queue.
