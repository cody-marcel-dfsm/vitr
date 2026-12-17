## Step: rank

Rank the alternative proposals given as data. Each is a complete proposal for the same problem.
Judge each against the ranking criteria given as data and the project's corpus, and order them
best first. There is no verdict and no finding: the ranking tells the agent which alternative to
propose.

Put every alternative's id in `ranking` exactly once, best first, with a short `rationale` that
names the criteria that placed it there. When two alternatives are equally good, put the one that
appears first in the data first.
