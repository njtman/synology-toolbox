const supported = [".heic", ".mov", ".mp4"];

export function searchQueries(requested = supported) {
  const list = Array.isArray(requested) ? requested : [requested];
  const queries = list.map(value => "." + value.trim().toLowerCase().replace(/^\./, ""));
  if (!queries.length || queries.some(query => !supported.includes(query))) {
    throw new Error("Choose HEIC, MOV or MP4.");
  }
  return [...new Set(queries)];
}

export function searchQuery(extension = "heic") {
  if (typeof extension !== "string") throw new Error("Expected one format per search.");
  return searchQueries(extension)[0];
}
