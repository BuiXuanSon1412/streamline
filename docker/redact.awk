# Stream keys are part of the ingest path. Hide them before a line reaches the logs.
{
	gsub(/ingest\/[A-Za-z0-9._~%-]+/, "ingest/[redacted]")
	print
	fflush()
}
