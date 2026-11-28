# Remove secrets before a line reaches the logs: stream keys (part of the ingest
# path) and the credentials embedded in relay and auth URLs.
{
	gsub(/ingest\/[A-Za-z0-9._~%-]+/, "ingest/[redacted]")
	gsub(/pass=[A-Za-z0-9._~%-]+/, "pass=[redacted]")
	gsub(/:\/\/[^\/ "@]+:[^\/ "@]+@/, "://[redacted]@")
	print
	fflush()
}
