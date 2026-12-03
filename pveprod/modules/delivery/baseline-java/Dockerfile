FROM harbor.k8s.internal.egon.top/stage11-platform/temurin-jre@sha256:334f294a3edd3fc7c2a7b12ed0f4b3f43c2e9bd39de2867996b4ae6a652721bf
ARG SOURCE_COMMIT=unknown
ARG SOURCE_VERSION=""
ENV BASELINE_COMMIT=${SOURCE_COMMIT} BASELINE_VERSION=${SOURCE_VERSION}
WORKDIR /app
COPY --chown=10001:10001 target/baseline.jar /app/baseline.jar
USER 10001:10001
EXPOSE 8080
ENTRYPOINT ["java", "-jar", "/app/baseline.jar"]
