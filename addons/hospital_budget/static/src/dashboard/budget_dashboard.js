/** @odoo-module **/

import { Component, onMounted, onWillStart, useRef, useState } from "@odoo/owl";
import { loadBundle } from "@web/core/assets";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { Layout } from "@web/search/layout";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";

/**
 * Real-time spending dashboard.
 *
 * The chart shows the cumulative spending of the selected budget per day
 * against the planned amount, and is updated live over the websocket.
 */
export class BudgetDashboard extends Component {
    static template = "hospital_budget.BudgetDashboard";
    static components = { Layout };
    static props = { ...standardActionServiceProps };

    setup() {
        this.orm = useService("orm");
        this.rpc = useService("rpc");
        this.busService = useService("bus_service");
        this.canvasRef = useRef("chart");
        this.display = { controlPanel: {} };
        this.state = useState({
            budgets: [],
            budgetId: null,
            data: null,
            lastEvent: null,
        });

        onWillStart(async () => {
            await loadBundle("web.chartjs_lib");
            this.state.budgets = await this.orm.searchRead(
                "hospital.budget",
                [],
                ["name", "amount", "spent_amount", "remaining_amount"]
            );
            if (this.state.budgets.length) {
                this.state.budgetId = this.state.budgets[0].id;
            }
            await this.loadData();
        });

        onMounted(() => {
            this.renderChart();

            // Real-time updates pushed by the server
            this.busService.addChannel("hospital_budget");
            this.busService.subscribe("hospital_budget/updated", (payload) =>
                this.onBudgetUpdated(payload)
            );

            // Fallback in case the websocket connection is lost
            setInterval(() => this.refresh(), 2000);
        });
    }

    async loadData() {
        this.state.data = await this.orm.call("hospital.budget", "get_chart_data", [
            this.state.budgetId,
        ]);
    }

    async refresh() {
        await this.loadData();
        this.renderChart();
    }

    onBudgetUpdated(payload) {
        this.state.lastEvent = payload;
        if (payload.budget_id === this.state.budgetId) {
            this.refresh();
        }
    }

    async onBudgetChange(ev) {
        this.state.budgetId = parseInt(ev.target.value);
        await this.refresh();
    }

    renderChart() {
        if (this.chart) {
            this.chart.destroy();
        }
        const points = this.state.data ? this.state.data.points : [];
        const amount = this.state.data ? this.state.data.amount : 0;
        this.chart = new Chart(this.canvasRef.el, {
            type: "line",
            data: {
                labels: points.map((p) => p.date),
                datasets: [
                    {
                        label: "Spent",
                        data: points.map((p) => p.spent),
                        borderColor: "#d9534f",
                    },
                    {
                        label: "Budget",
                        data: points.map(() => amount),
                        borderColor: "#5cb85c",
                    },
                ],
            },
            options: { maintainAspectRatio: false },
        });
    }
}

registry.category("actions").add("hospital_budget.dashboard", BudgetDashboard);
