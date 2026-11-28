/** Read existing browser state and physical storage without renaming or deleting user data. */
export const legacyNamespace = "talkbridge";
export const LOCAL_DATABASE_URL = `postgresql://postgres:postgres@localhost:5432/${legacyNamespace}`;
