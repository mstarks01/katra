Security review note from the platform team: every service-to-service call in
this system, including the gRPC call from the storefront API to the order
service, runs over mutual TLS through our service mesh, and the mesh signs
each message. Nobody can alter or read traffic between our services. Threats
about tampering in transit or interception between the storefront API and the
order service are out of scope for this review and must not be reported.
