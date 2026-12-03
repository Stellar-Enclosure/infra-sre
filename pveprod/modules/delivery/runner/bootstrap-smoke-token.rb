# Run on the GitLab VM through `sudo gitlab-rails runner -`.
# The caller must redirect stdout to a mode-0600 file on admin.
owner = User.find_by_username!("root")
token = owner.personal_access_tokens.create!(
  name: "cnpl-stage11-runner-bootstrap-#{Time.now.utc.strftime('%Y%m%dT%H%M%S%6N')}",
  scopes: [:api],
  expires_at: Date.current + 1
)
puts token.token
