module small_fifo (
    input  wire       clk,
    input  wire       rst,
    input  wire       push,
    input  wire       pop,
    input  wire [7:0] din,
    output wire [7:0] dout,
    output wire       full,
    output wire       empty
);
    reg [7:0] memory [0:3];
    reg [1:0] read_pointer;
    reg [1:0] write_pointer;
    reg [2:0] level;

    assign full  = (level == 3'd3);
    assign empty = (level == 3'd0);
    assign dout  = memory[read_pointer];

    wire do_push = push && !full;
    wire do_pop  = pop && !empty;

    always @(posedge clk) begin
        if (rst) begin
            read_pointer  <= 2'd0;
            write_pointer <= 2'd0;
            level         <= 3'd0;
        end else begin
            if (do_push) begin
                memory[write_pointer] <= din;
                write_pointer         <= write_pointer + 2'd1;
            end
            if (do_pop)
                read_pointer <= read_pointer + 2'd1;
            if (do_push && !do_pop)
                level <= level + 3'd1;
            else if (do_pop && !do_push)
                level <= level - 3'd1;
        end
    end
endmodule
