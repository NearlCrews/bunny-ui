/** What each permission lets a person, a rule, or another program do. */
export const permissionLabels: Readonly<Record<string, string>> = {
  "observe:read": "see radios and the map",
  "messages:read": "read messages",
  "messages:send": "send messages",
  "radio:command": "send radio commands",
  "rules:manage": "change rules and alerts",
  "analysis:use": "ask questions about the mesh",
  "analysis:cloud": "send questions to a cloud service",
  admin: "administer the installation",
};
