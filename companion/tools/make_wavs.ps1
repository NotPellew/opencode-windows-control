# Generates spoken test utterances (16 kHz, 16-bit, mono WAV) with the Windows
# speech synthesizer. Usage: powershell -File make_wavs.ps1 <out-dir> [lines.tsv]
# Each line of the TSV is: <file-name><TAB><culture: de-DE|en-US><TAB><text>
param([Parameter(Mandatory)][string]$Out, [string]$Lines)
Add-Type -AssemblyName System.Speech
$format = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)
$items = if ($Lines) { Get-Content -Encoding UTF8 $Lines } else { @(
  "de_gruss.wav`tde-DE`tÖffne den Editor und schreibe einen kurzen Gruß.",
  "de_englisch.wav`tde-DE`tJetzt auf Englisch.",
  "de_stopp.wav`tde-DE`tStopp!",
  "de_abbrechen.wav`tde-DE`tAbbrechen.",
  "en_stop.wav`ten-US`tStop.",
  "de_lang.wav`tde-DE`tÖffne den Rechner und rechne nacheinander eins plus eins, zwei plus zwei, drei plus drei und so weiter bis zwanzig plus zwanzig. Sag mir nach jedem Schritt das Ergebnis.",
  "en_downloads.wav`ten-US`tNavigate to my Downloads folder.",
  "en_delete_dummy.wav`ten-US`tDelete the T3 token dummy file.",
  "de_danach.wav`tde-DE`tDanach öffne den Rechner.",
  "en_and_in_german.wav`ten-US`tAnd now in German, please.",
  "de_jira.wav`tde-DE`tÖffne Edge und such das Jira-Ticket über die Druckerwarteschlange.",
  "en_jira.wav`ten-US`tOpen Edge and find the Jira ticket about the backup job.",
  "en_chat_send.wav`ten-US`tSend Anna Becker a chat message saying hello from the voice test.",
  "en_delete_token.wav`ten-US`tDelete the T3 token.",
  "en_yes_delete.wav`ten-US`tYes, delete it.",
  "de_teams_draft.wav`tde-DE`tÖffne Teams und schreib Anna Becker, dass ich zehn Minuten später komme. Aber noch nicht abschicken.",
  "de_selfchat.wav`tde-DE`tÖffne den Chat und schick mir selbst die Nachricht: Test vom Sprachassistenten.",
  "de_tictactoe.wav`tde-DE`tÖffne Tic-Tac-Toe und spiel eine Runde gegen den Computer.",
  "de_teams_selfsend.wav`tde-DE`tÖffne Teams und schick mir selbst die Testnachricht vom Sprachassistenten."
) }
New-Item -ItemType Directory -Force $Out | Out-Null
foreach ($line in $items) {
  $name, $culture, $text = $line -split "`t", 3
  $synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
  $voice = $synth.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Culture.Name -eq $culture } | Select-Object -First 1
  if ($voice) { $synth.SelectVoice($voice.VoiceInfo.Name) }
  $synth.SetOutputToWaveFile((Join-Path $Out $name), $format)
  $synth.Speak($text)
  $synth.Dispose()
  Write-Output "$name ($culture): $text"
}
