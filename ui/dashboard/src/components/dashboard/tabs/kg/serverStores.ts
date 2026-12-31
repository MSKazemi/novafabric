/**
 * Where the server keeps the knowledge-graph stores. `nova kg` run without these options
 * uses `./.nova/kg/` of the current directory, which is another store.
 */
export const SERVER_STORE_NOTE =
  "<capsule_dir> is the server's capsule directory; these are the default files, unless NOVA_KG_* is set on the server";

export const SERVER_ALIAS_DB = '<capsule_dir>/.nova/kg/alias.db';
export const SERVER_QUEUE_DB = '<capsule_dir>/.nova/kg/review_queue.db';
export const SERVER_GRAPH = '<capsule_dir>/.nova/kg/nova_kg.kuzu';
