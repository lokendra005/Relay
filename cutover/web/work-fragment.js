export const teamChannel = key => ['general','engineering','support','finance','operations','marketing','product','people'].includes(key)

// Carry only known workspace routes across sign-in. The server still checks workspace access.
export function workFragment(hash) {
  const memory=hash.match(/^#memory\/([a-z]+)$/)
  if(memory && (teamChannel(memory[1]) || ['sales','procurement'].includes(memory[1])))return hash
  const team = hash.match(/^#([a-z]+)(?:\/edit\/[a-f0-9]{32}(?:\/[1-4])?)?$/)
  if(team && teamChannel(team[1]))return hash
  return /^#(?:sales|procurement|monitor|connect|run\/[a-f0-9]{32})$/.test(hash) ? hash : ''
}
