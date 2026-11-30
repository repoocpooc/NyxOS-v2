V=$PREFIX/opt/vendor/lib
mkdir -p "$V"
copy_lib() {
  local name=$1
  [ -e "$V/$name" ] && return
  [ -e "/system/lib64/$name" ] && return
  [ -e "/vendor/lib64/$name" ] || return
  cp "/vendor/lib64/$name" "$V/$name" && chmod 644 "$V/$name"
  patchelf --set-rpath '$ORIGIN' "$V/$name"
  echo "copied  $name"
  for dep in $(readelf -d "$V/$name" 2>/dev/null | sed -ne 's|.*NEEDED.*\[\(.*\)\]|\1|p') \
             $(strings "$V/$name" | grep -oE 'lib[A-Za-z0-9_+.-]+\.so' | sort -u); do
    copy_lib "$dep"
  done
}
copy_lib libOpenCL_adreno.so
for f in $(strings "$V/libOpenCL.so" | grep -oE 'lib[A-Za-z0-9_+.-]+\.so' | sort -u); do copy_lib "$f"; done
echo "== libraries now in $V:"
ls "$V"
