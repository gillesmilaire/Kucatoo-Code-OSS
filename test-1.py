from model_harness import ModelHarness
h = ModelHarness()
s = h.status()
print(f'Version:     {s[\"version\"]}')
print(f'Status:      {s[\"status\"]}')
print(f'Models:      {s[\"model_count\"]}')
print(f'Default:     {s[\"default_model\"]}')
