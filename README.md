# veridion-files

Path: the detective path was used to identify proxies and rationale detailed in evaluation.txt.
Proxies used: label, specifically, words in label and company type (PF, SRL, SA), and website.
Rationale: The company type is used to deduce the size of the company as PF has ≤3 employees and SA has to publish its annual reports so the necessary information is available. For SRL additional layers of analysis have been implemented: classification of company based on the word to determine industry type and identifying the website to extract more information about the identity and size of the business.
Code for Part 5 (developed with Claude Sonnet 5.6): split_companies.py to classify companies by type and look for their website; classify_srl.py to classify companies based on industry type.
Input: firme1000.csv created from the first data rows of the od_firme.csv file to limit processing time.
Output: categories of companies lists: other.csv, pf.csv , sa.csv,  srl.csv; websites of srl companies list: found.csv; srl industry type: srl_classified.csv.

No values have been provided as for SA companies the extraction is fairly straightforward from annual reports for both revenue and employees, for PF companies the employee count is ≤3. For PF revenue and SRL, the websites found or Veridion’s database can be leveraged to identify an average value and interval for the data we need. At the same time the Linkedin account can be used to estimate the number of employees but more processing would be required. More analysis is necessary but this is the basic structure I propose.
