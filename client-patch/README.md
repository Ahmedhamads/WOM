# The one client change: offline -> online

The build in `../src` never opens a socket, so no server can be reached from it.
The switch is one field:

    wom/service/mobile/MobileConnectionService.as
    public static var offlineEnabled:Boolean = true;      <- current
    public static var offlineEnabled:Boolean = false;     <- what a server build needs

Nothing else has to change while the server stays at `http://womel.falixsrv.me:21871`,
because the register URL, `END_POINT` and the remote-asset prefix already point there.
The game socket address is not compiled in: it arrives in the `getMobileUser` reply
as `ip` + `port`, so the server decides where the client connects.

## How to build it

1. Decompile (already done in `../decompiled`, 3,563 files):

       java -jar ffdec.jar -export script decompiled wom-client-mobile.swf

2. Flip the field above in `decompiled/scripts/wom/service/mobile/MobileConnectionService.as`.

3. Recompile the script back into the SWF. This is the step that needs a tool with an
   ActionScript compiler; ffdec's CLI `-importScript` does not do it headlessly, its
   GUI does (open the SWF, edit the field in the script editor, Save).

4. Rebuild the APK: copy the new `assets/wom-client-mobile.swf` over the old one inside
   the unpacked APK tree and zip it again, `AndroidManifest.xml`, `classes.dex`,
   `resources.arsc`, `res/`, `lib/` and `META-INF/AIR/` unchanged.

5. Sign it. Android 11+ rejects v1-only signatures, so this needs `apksigner` with
   v2 enabled, not plain `jarsigner`:

       zipalign -f 4 unsigned.apk aligned.apk
       apksigner sign --ks keystore.jks --v1-signing-enabled true --v2-signing-enabled true \
         --out wom-online.apk aligned.apk

Keep the keystore: updates have to be signed with the same key or Android refuses
to install over the previous build.

## What I could not finish here

Steps 1 and 2 are done and the patch is a one-line edit. Step 3 is where this
environment runs out of tools: ffdec's headless import of an edited script did not
work (no documented CLI syntax, and its examples list has none for `importScript`),
and the bytecode-level edit of the field's default value needs a correct ABC parse
that I did not get to converge. Step 5 needs `apksigner` from Android build-tools,
which is a download this box does not have.

Whoever picks this up: do step 3 in ffdec's GUI (two minutes), then steps 4 and 5.
The server side is ready for it.

## What a server build actually needs in the client

1. `MobileConnectionService.offlineEnabled = false` (the switch above).
2. `MobileExternalInterfaceEventCommand.END_POINT` -> `http://womdam.falix.app:55400/ab/`
   (it is the base for both `language/get` and `handshake`, so one edit covers both).
3. `MobileGuestNamingPopUp` / `MobileGuestNamingPopUpMediator`: the register URL is a
   **separate** string constant, still `http://womel.falixsrv.me:21871/account/register`.
   If the APK that was rebuilt only had `END_POINT` patched, the in-app register button
   still posts to the old host. The server serves `/account/register`, so pointing that
   constant at the same host makes registration work.
4. Nothing else: the game socket address arrives in the `authenticate` reply as `ip`+`port`.

The language document needs no client change; it comes from the server (see
`docs/first-run.md`).
