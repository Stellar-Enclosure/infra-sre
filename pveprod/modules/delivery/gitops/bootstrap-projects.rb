# Run on the GitLab VM with gitlab-rails runner. Standard output contains tokens.
require 'json'

owner = User.find_by_username('root')
abort 'Expected GitLab root owner' unless owner&.admin?

def project_for(owner, name)
  path = "root/#{name}"
  project = Project.find_by_full_path(path)
  if project.nil?
    project = Projects::CreateService.new(owner, {
      name: name, path: name, namespace_id: owner.namespace.id,
      visibility_level: Gitlab::VisibilityLevel::PRIVATE,
    }).execute
  end
  abort "Expected private project #{path}" unless project.persisted? && project.private? && project.full_path == path
  project
end

def token_for(owner, project, name, role, scopes, days)
  token_name = "pveprod11-#{name}"
  active = PersonalAccessToken.active.find_by(name: token_name)
  abort "Existing active token #{token_name}. Reuse the protected issuance record." if active
  response = ResourceAccessTokens::CreateService.new(owner, project, {
    name: token_name,
    scopes: scopes,
    expires_at: Date.current + days,
    access_level: role,
  }).execute
  abort response.message unless response.success?
  token = response.payload.fetch(:access_token)
  { token: token.token, id: token.id }
end

records = {}
%w[baseline-java baseline-spa baseline-gitops].each do |name|
  project = project_for(owner, name)
  records[name] = {
    id: project.id,
    url: project.http_url_to_repo,
    operator: token_for(owner, project, "#{name}-operator", Gitlab::Access::MAINTAINER,
                        %i[api write_repository], 1),
  }
  next unless name == 'baseline-gitops'

  %w[java spa].each do |component|
    records[name][component] = token_for(owner, project, "#{component}-gitops-mr", Gitlab::Access::DEVELOPER,
                                        %i[api write_repository], 90)
  end
  records[name][:argo] = token_for(owner, project, 'gitops-argocd', Gitlab::Access::REPORTER,
                                   %i[read_repository], 90)
end

puts JSON.generate(records)
