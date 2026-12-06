FROM redgate/flyway:13.4.0

# The release workflow publishes this image by its content digest.  No database
# URL, password, or application configuration is baked into the artifact.
COPY backend/migrations/flyway.conf /flyway/conf/flyway.conf
COPY backend/migrations/sql /flyway/sql

ENTRYPOINT ["flyway"]
