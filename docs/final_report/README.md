# Capstone final report builder

`build_final_report.js` generates `docs/ReportBox_Capstone_Final_Report.docx`. All report text lives in this script; edit it, then rebuild.

```powershell
cd docs/final_report
npm install          # once: installs the docx package
npm run build        # writes ../ReportBox_Capstone_Final_Report.docx
```

To write somewhere else: `node build_final_report.js <path.docx>`.

Rebuilding overwrites the .docx, including anything typed into it in Word (such as the GitHub and video links in section 1). Either put the links into the script (search for `[Paste`) or add them in Word after the last rebuild. After opening the file in Word, accept the prompt to update fields so the contents page is filled in.
