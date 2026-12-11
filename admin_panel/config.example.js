// Copy to config.js and fill in your project's values (Supabase dashboard >
// Project Settings > API). Both are public by design: the anon (publishable)
// key can only do what Row Level Security allows, which is nothing without a
// team login. NEVER put the service_role / secret key here: it bypasses RLS
// and belongs only in the pipeline's .env.
window.ADMIN_CONFIG = {
  supabaseUrl: 'https://YOUR-PROJECT.supabase.co',
  supabaseAnonKey: 'YOUR-ANON-OR-PUBLISHABLE-KEY',
};
