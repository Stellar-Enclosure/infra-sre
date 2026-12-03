# Emit phase-11 GitOps publisher credentials only to the administrator's 0600 file.
require 'json'
repo = Project.find_by_full_path('root/baseline-gitops')
root = User.find_by_username('root')
abort 'Unexpected Demo GitOps project' unless repo&.private? && repo.id == 5 && root&.admin?
branch = repo.protected_branches.find_by!(name: 'main')
abort 'Unexpected main protection' unless branch.push_access_levels.size == 1 &&
  branch.merge_access_levels.size == 1 && branch.merge_access_levels.first.access_level == 40 &&
  [0, 40].include?(branch.push_access_levels.first.access_level) && !branch.allow_force_push
names = %w[java spa].to_h { |component| [component, "pveprod11-#{component}-gitops-push"] }
abort 'A new publish credential already exists. Reuse its controlled issuance file.' if
  PersonalAccessToken.active.where(name: names.values).exists?
result = names.transform_values do |name|
  response = ResourceAccessTokens::CreateService.new(root, repo, {
    name: name, scopes: %i[write_repository], expires_at: Date.current + 90,
    access_level: Gitlab::Access::MAINTAINER,
  }).execute
  abort response.message unless response.success?
  token = response.payload.fetch(:access_token)
  { token: token.token, id: token.id }
end
branch.push_access_levels.first.update!(access_level: Gitlab::Access::MAINTAINER)
puts JSON.generate(result)
