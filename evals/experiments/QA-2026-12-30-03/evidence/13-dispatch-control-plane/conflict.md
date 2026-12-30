On-call runbook for the schedule importer.

The work order endpoint of the dispatch API takes no credential. The importer
posts to it from the corporate network, and the API accepts each request.
