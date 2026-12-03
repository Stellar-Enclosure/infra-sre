# Add only the registered admin relay host and port to GitLab's outbound allowlist.
settings = ApplicationSetting.current
raw = settings.outbound_local_requests_whitelist
abort "Expected an array in outbound local request settings" unless raw.is_a?(Array)
endpoint = "admin.mgmt.internal.egon.top:9443"
settings.update!(outbound_local_requests_whitelist: raw | [endpoint]) unless raw.include?(endpoint)
abort "Webhook relay allowlist was not persisted" unless settings.reload.outbound_local_requests_whitelist.include?(endpoint)
puts "GitLab webhook relay allowlisted by exact host and port"
