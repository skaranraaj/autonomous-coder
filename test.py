from diagnostician import clean_code_text

bad = "import React from 'react';\n+\n+  const handleUploadClick = () => {\n+    if (x) {\n+      y.click();\n+    }\n  };\nexport default App;"
print(clean_code_text(bad))

bad_py = "def f():\n+\n+    x = 1\n+    if x:\n+        return x\n    return 0"
print(clean_code_text(bad_py))
# must produce valid indentation: 4-space x/if, 8-space return