FROM harbor.k8s.internal.egon.top/stage11-platform/nginx-unprivileged@sha256:1e31c2253d7f0ff6f02ebc801a2c9d9b7dc5ecb8046816d59e25dc822e9cf0f7
ARG SOURCE_COMMIT
ARG SOURCE_VERSION
LABEL org.opencontainers.image.revision="${SOURCE_COMMIT}" \
      org.opencontainers.image.version="${SOURCE_VERSION}"
COPY nginx/default.conf /etc/nginx/conf.d/default.conf
COPY dist/ /srv/baseline/
USER 101:101
ENTRYPOINT ["nginx"]
CMD ["-g", "daemon off;"]
