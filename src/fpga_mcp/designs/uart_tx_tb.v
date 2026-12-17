`timescale 1ns / 1ps

module uart_tx_tb;
    localparam CLKS_PER_BIT = 8;
    localparam BIT_TIME     = CLKS_PER_BIT * 10;

    reg        clk = 1'b0;
    reg        rst = 1'b1;
    reg        start = 1'b0;
    reg  [7:0] data = 8'h00;
    wire       tx;
    wire       busy;
    integer    errors = 0;

    uart_tx #(.CLKS_PER_BIT(CLKS_PER_BIT)) dut (
        .clk(clk), .rst(rst), .start(start), .data(data), .tx(tx), .busy(busy)
    );

    always #5 clk = ~clk;

    task send_and_check(input [7:0] value);
        reg [7:0] received;
        integer   k;
        begin
            @(negedge clk);
            data  = value;
            start = 1'b1;
            @(negedge clk);
            start = 1'b0;
            if (tx !== 1'b0) begin
                $display("FAIL: no start bit for 0x%02h at t=%0t", value, $time);
                errors = errors + 1;
            end
            // Sample each data bit in the middle of its bit period.
            #(BIT_TIME + BIT_TIME / 2 - 10);
            for (k = 0; k < 8; k = k + 1) begin
                received[k] = tx;
                #(BIT_TIME);
            end
            if (tx !== 1'b1) begin
                $display("FAIL: no stop bit for 0x%02h at t=%0t", value, $time);
                errors = errors + 1;
            end
            if (received !== value) begin
                $display("FAIL: sent 0x%02h, line carried 0x%02h", value, received);
                errors = errors + 1;
            end
            wait (busy == 1'b0);
        end
    endtask

    initial begin
        $dumpfile("uart_tx_tb.vcd");
        $dumpvars(0, uart_tx_tb);
        repeat (3) @(posedge clk);
        rst = 1'b0;
        @(posedge clk);
        if (tx !== 1'b1) begin
            $display("FAIL: line not idle high after reset");
            errors = errors + 1;
        end
        send_and_check(8'h55);
        send_and_check(8'hA3);
        send_and_check(8'h00);
        send_and_check(8'hFF);
        if (errors == 0) $display("PASS: uart_tx_tb");
        else $display("FAIL: uart_tx_tb with %0d errors", errors);
        $finish;
    end
endmodule
